"""Owner-controlled loopback operation-roster development qualification."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
from pathlib import Path
import queue
import sqlite3
import statistics
import tempfile
import threading
import time
from uuid import uuid4

from scripts.titan_local_workload import digest, observation, summarize

CONTRACT = Path(__file__).with_name("titan_roster_wire_contract.json")
CONTRACT_SHA = "88643d5bf355b2b98722c94d92a6059ddfddbea8fe706b34a5075c4e122fff0e"
SOURCE_VERSION = "roster-wire-v1"
TARGET_VERSION = "roster-workload-v1"


def plan():
    raw = CONTRACT.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != CONTRACT_SHA:
        raise ValueError("frozen roster changed")
    return json.loads(raw)


def expected(operator, operands):
    # Independent simple fixture oracle, never import detector arithmetic.
    if operator == "minimum":
        return min(operands)
    if operator == "distinct_count":
        return len(set(operands))
    if operator == "quotient_trunc":
        a, b = operands
        return (-1 if (a < 0) != (b < 0) else 1) * (abs(a) // abs(b))
    if operator == "identity":
        return operands[0]
    if operator == "sum":
        return sum(operands)
    raise ValueError(operator)


class ChildRejected(Exception):
    def __init__(self, ids):
        super().__init__("actual dependency returned failure")
        self.ids = ids


def acquire_case(name, modes, omitted, spec):
    declared = {
        service: (op, operator, operands)
        for service, op, operator, operands in spec["required_probes"][
            "timeseries_metrics"
        ]
    }
    hidden = {tuple(x) for x in omitted}
    traces = []
    trials = []
    queue_rows = []
    sqlite_rows = []
    health = {}
    epoch = time.perf_counter_ns()
    slot = queue.Queue(1)
    if modes.get("mail_queue") == "full":
        slot.put_nowait("existing_job")

    def clock():
        return time.perf_counter_ns() - epoch

    with tempfile.TemporaryDirectory() as directory:
        owners = {}
        paths = {}
        for svc in ("stock", "ledger"):
            path = Path(directory) / (svc + ".db")
            db = sqlite3.connect(path, timeout=0)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE quantities(value INTEGER)")
            db.executemany(
                "INSERT INTO quantities VALUES (?)", [(v,) for v in declared[svc][2]]
            )
            db.commit()
            if modes.get(svc) == "locked":
                db.execute("BEGIN IMMEDIATE")
            owners[svc] = db
            paths[svc] = path
        server = None

        def request(path, trace, parent=None, inputs=None):
            connection = HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=5
            )
            try:
                headers = {"x-trace-id": trace}
                if parent:
                    headers["x-parent-id"] = parent
                if inputs is not None:
                    headers["x-operands"] = json.dumps(inputs)
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                payload = json.loads(response.read())
                return response.status, response.getheader("x-span-id"), payload
            finally:
                connection.close()

        def operation(service, op, operator, operands, scope, workflow=False):
            # Values are read from the actual direct request, native DB rows,
            # or actual dependency responses; never inferred from fault labels.
            if workflow:
                children = []
                for child in ("stock", "ledger", "quote", "mail_queue"):
                    status, span_id, body = request(
                        "/op/" + child, scope["trace"], scope["id"], declared[child][2]
                    )
                    scope["attempts"].append(
                        {
                            "call_id": uuid4().hex,
                            "service": child,
                            "attempts": [
                                {
                                    "span_id": span_id,
                                    "outcome": "FAILED"
                                    if status >= 400
                                    else "RETURNED",
                                }
                            ],
                        }
                    )
                    children.append((status, span_id, body))
                failed = [i for code, i, _ in children if code >= 400]
                if failed:
                    raise ChildRejected(failed)
                operands = [v["value"] for _, _, v in children]
                actual = sum(operands) + int(modes.get(service) == "wrong")
                return actual, "sum", operands
            if service in ("stock", "ledger"):
                connection = sqlite3.connect(
                    paths[service], timeout=spec["db_timeout_ms"] / 1000
                )
                start = clock()
                err = None
                try:
                    with connection:
                        connection.execute("BEGIN IMMEDIATE")
                        operands = [
                            v[0]
                            for v in connection.execute(
                                "SELECT value FROM quantities ORDER BY rowid"
                            )
                        ]
                        expression = (
                            (
                                "MAX(value)"
                                if modes.get(service) == "wrong"
                                else "MIN(value)"
                            )
                            if service == "stock"
                            else (
                                "COUNT(value)"
                                if modes.get(service) == "wrong"
                                else "COUNT(DISTINCT value)"
                            )
                        )
                        actual = connection.execute(
                            "SELECT " + expression + " FROM quantities"
                        ).fetchone()[0]
                    return actual, operator, operands
                except sqlite3.OperationalError as exc:
                    err = exc.sqlite_errorcode
                    raise
                finally:
                    sqlite_rows.append(
                        {"service": service, "code": err, "elapsed_ns": clock() - start}
                    )
                    connection.close()
            if service == "mail_queue":
                full = slot.full()
                depth = slot.qsize()
                begin = clock()
                failed = False
                try:
                    slot.put("dispatch", timeout=spec["queue_timeout_ms"] / 1000)
                except queue.Full:
                    failed = True
                    raise
                finally:
                    queue_rows.append(
                        {
                            "depth": depth,
                            "blocked": full,
                            "failed": failed,
                            "ns": clock() - begin,
                        }
                    )
                slot.get_nowait()
                return 1, operator, operands
            actual = expected(operator, operands)
            if modes.get(service) == "wrong":
                if operator == "quotient_trunc":
                    actual = operands[0] // operands[1]
                else:
                    actual += 1
            return actual, operator, operands

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path.startswith("/health/"):
                    body = b'{"alive":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                workflow = self.path == "/workflow"
                service = "aggregate" if workflow else self.path.rsplit("/", 1)[-1]
                op, operator, _ = declared[service]
                if workflow:
                    op = "workflow_total"
                operands = json.loads(self.headers.get("x-operands", "[]"))
                start = clock()
                trace = self.headers["x-trace-id"]
                span_id = uuid4().hex
                scope = {"trace": trace, "id": span_id, "attempts": []}
                input_error = None
                sqlite_error = None
                actual = None
                rejected = []
                try:
                    actual, operator, operands = operation(
                        service, op, operator, operands, scope, workflow
                    )
                    status, outcome = 200, "success"
                except ChildRejected as exc:
                    status, outcome = 503, "dependency_rejection"
                    rejected = exc.ids
                except (sqlite3.OperationalError, queue.Full) as exc:
                    status, outcome = 503, "local_exception"
                    input_error = type(exc).__name__
                    sqlite_error = getattr(exc, "sqlite_errorcode", None)
                end = clock()
                # For direct operation endpoints the observed computation itself
                # is the request operation; there is no separate later guard.
                trial = {
                    "trial_id": span_id,
                    "operation": op,
                    "outcome": {
                        "success": "RETURNED",
                        "dependency_rejection": "DEPENDENCY_FAILURE",
                        "local_exception": "EXCEPTION",
                    }[outcome],
                    "dependency_attempts": scope["attempts"],
                }
                functional = None
                if actual is not None:
                    functional = {
                        "trial_id": span_id,
                        "operation": op,
                        "expected": expected(operator, operands),
                        "actual": actual,
                        "equality_contract": {
                            "operator": operator,
                            "operands": operands,
                        },
                    }
                    trial.update(expected=functional["expected"], actual=actual)
                if input_error is not None:
                    trial["exception_type"] = input_error
                if service in paths:
                    trial["database_engine"] = "sqlite"
                    trial["sqlite_operation"] = op
                    if sqlite_error is not None:
                        trial["sqlite_errorcode"] = sqlite_error
                trials.append(
                    {"service": service, "execution": trial, "functional": functional}
                )
                traces.append(
                    {
                        "trace_id": trace,
                        "span_id": span_id,
                        "parent_span_id": self.headers.get("x-parent-id"),
                        "service": service,
                        "started_ns": start,
                        "ended_ns": end,
                        "status_code": status,
                        "outcome": outcome,
                        "child_span_ids": [
                            a["span_id"]
                            for g in scope["attempts"]
                            for a in g["attempts"]
                        ],
                        "failed_dependency_span_ids": rejected,
                        "contract_violations": int(
                            functional is not None and functional["expected"] != actual
                        ),
                    }
                )
                body = json.dumps(
                    {"value": actual}
                    if status == 200
                    else {"error": "operation failed"}
                ).encode()
                self.send_response(status)
                self.send_header("x-span-id", span_id)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            for _ in range(spec["requests"]):
                for service in sorted(declared):
                    request("/op/" + service, uuid4().hex, inputs=declared[service][2])
                request("/workflow", uuid4().hex, inputs=[])
            for service in sorted(declared):
                status, _, body = request("/health/" + service, uuid4().hex)
                health[service] = {
                    "status_code": status,
                    "healthy": body.get("alive") is True and status == 200,
                    "probe_scope": "process_liveness",
                }
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            for db in owners.values():
                db.close()
    if len(traces) != spec["requests"] * 10 or len(health) != len(declared):
        raise RuntimeError(f"incomplete actual local capture {len(traces)}")
    rows = []

    def add(kind, service, payload):
        row = (
            observation(kind, service, {}, "MISSING")
            if (service, kind) in hidden
            else observation(kind, service, payload)
        )
        rows.append(row)

    for service in sorted(declared):
        add("service_health", service, health[service])
        selected = [t for t in trials if t["service"] == service]
        functions = [t["functional"] for t in selected if t["functional"] is not None]
        executions = [t["execution"] for t in selected]
        metric = {
            "anomalous": False,
            "max_shift_score": 0,
            "attempted_sample_count": len(executions),
            "completed_sample_count": len(functions),
            "functional_observations": functions,
            "execution_observations": executions,
            "contract_failures": sum(r["actual"] != r["expected"] for r in functions),
        }
        add("timeseries_metrics", service, metric)
        if service in ("stock", "ledger"):
            physical = [s for s in sqlite_rows if s["service"] == service]
            add(
                "runtime_diagnostics",
                service,
                {
                    **metric,
                    "process_running": True,
                    "schema_present": True,
                    "database_engine": "sqlite",
                    "sqlite_errorcodes": [
                        r["code"] for r in physical if r["code"] is not None
                    ],
                    "database_attempt_count": len(physical),
                    "database_elapsed_ms": statistics.median(
                        r["elapsed_ns"] for r in physical
                    )
                    / 1e6,
                },
            )
        counts = Counter(
            (
                "sqlite_lock"
                if e.get("sqlite_errorcode") == sqlite3.SQLITE_BUSY
                else e.get("exception_type", "upstream")
            )
            for e in executions
            if e["outcome"] != "RETURNED"
        )
        add(
            "application_logs",
            service,
            {
                "total_lines": len(executions),
                "error_count": sum(counts.values()),
                "error_ratio": sum(counts.values()) / len(executions),
                "error_categories": dict(counts),
            },
        )
    add(
        "resource_queue_metrics",
        "mail_queue",
        {
            "saturated": all(q["blocked"] for q in queue_rows),
            "queue_depth": max(q["depth"] for q in queue_rows),
            "queue_capacity": slot.maxsize,
            "blocked_enqueue_count": sum(q["blocked"] for q in queue_rows),
            "failed_enqueue_count": sum(q["failed"] for q in queue_rows),
            "enqueue_attempt_count": len(queue_rows),
            "queue_wait_ms": statistics.median(q["ns"] for q in queue_rows) / 1e6,
            "pool_utilization": float(
                max(q["depth"] for q in queue_rows) / slot.maxsize
            ),
        },
    )
    add("service_dependencies", "aggregate", {"edges": spec["graph"]})
    # Each request trace is a finite observed call graph, not causal authority.
    if ("aggregate", "distributed_traces") not in hidden:
        for trace in sorted({s["trace_id"] for s in traces}):
            observed = [s for s in traces if s["trace_id"] == trace]
            by_id = {s["span_id"]: s for s in observed}
            edges = {}
            for s in observed:
                if s["parent_span_id"] in by_id:
                    edge = (by_id[s["parent_span_id"]]["service"], s["service"])
                    pair = edges.setdefault(edge, {"calls": 0, "errors": 0})
                    pair["calls"] += 1
                    pair["errors"] += int(s["status_code"] >= 400)
            add(
                "distributed_traces",
                "aggregate",
                {
                    "spans": observed,
                    "edges": [list(k) for k in edges],
                    "edge_stats": {"->".join(k): v for k, v in edges.items()},
                },
            )
    else:
        add("distributed_traces", "aggregate", {})
    return {
        "case": name,
        "records": rows,
        "observed_at": datetime.now(UTC).isoformat(),
        "business_spans": len(traces),
        "liveness_requests": len(health),
    }


def acquire():
    p = plan()
    cases = []
    for name, modes, omitted, truth in p["cases"]:
        row = acquire_case(name, modes, omitted, p)
        row["truth"] = truth
        cases.append(row)
    return {
        "protocol_sha256": CONTRACT_SHA,
        "cases": cases,
        "cases_sha256": digest(cases),
    }


def normalize(records, at):
    from backend.investigator.evidence_model import build_evidence_record
    from backend.probes.read_only_collectors import collect_request_trace_evidence

    out = []
    for i, row in enumerate(records):
        service = row["target"]
        kind = row["kind"]
        payload = row["payload"]
        source = (
            "ops.runtime"
            if kind == "runtime_diagnostics"
            else f"roster:{kind}:{service}"
        )
        if kind == "distributed_traces":
            source = f"{source}:{i}"
            if row["availability"] == "OBSERVED":
                out.append(
                    collect_request_trace_evidence(
                        service,
                        payload["spans"],
                        source_id=source,
                        observed_at=at,
                        ingested_at=at,
                    )
                )
                payload = {k: v for k, v in payload.items() if k != "spans"}
        out.append(
            build_evidence_record(
                source_kind=kind,
                target_service=service,
                source_id=source,
                source_version=SOURCE_VERSION,
                target_version=TARGET_VERSION,
                evidence_id=f"ev-{i}",
                observed_at=at,
                ingested_at=at,
                payload=payload,
                availability=row["availability"],
            )
        )
    return out


def fixed_scope_check(records, spec):
    """Transparent declared-cell comparator; no inference from hidden labels."""
    by_cell = {(r["kind"], r["target"]): r for r in records}
    specs = {
        service: (operation, operator, operands)
        for service, operation, operator, operands in spec["required_probes"][
            "timeseries_metrics"
        ]
    }
    faults = set()
    all_complete = True
    for kind, cells in spec["observation_roster"].items():
        for service, *_, measurement in cells:
            row = by_cell.get((kind, service))
            if row is None or row["availability"] != "OBSERVED":
                all_complete = False
                continue
            payload = row["payload"]
            name = measurement[0]
            if name == "transport_health":
                yes = (
                    payload.get("status_code") == 200 and payload.get("healthy") is True
                )
            elif name == "queue_admission":
                yes = (
                    0
                    <= payload["failed_enqueue_count"]
                    <= payload["blocked_enqueue_count"]
                    <= payload["enqueue_attempt_count"]
                    and 0 <= payload["queue_depth"] <= payload["queue_capacity"]
                    and payload["queue_capacity"] > 0
                    and payload["enqueue_attempt_count"] > 0
                )
                if yes and payload["failed_enqueue_count"] > 0:
                    faults.add(service)
            else:
                operation, operator, operands = specs[service]
                samples = [
                    r
                    for r in payload.get("functional_observations", [])
                    if r["operation"] == operation
                    and r["equality_contract"]
                    == {"operator": operator, "operands": operands}
                    and r["expected"] == expected(operator, operands)
                ]
                executions = {
                    r["trial_id"]: r
                    for r in payload.get("execution_observations", [])
                    if r["operation"] == operation
                }
                valid = [
                    r
                    for r in samples
                    if r["trial_id"] in executions
                    and executions[r["trial_id"]]["outcome"] == "RETURNED"
                    and not executions[r["trial_id"]]["dependency_attempts"]
                ]
                if name == "sqlite_terminal":
                    valid = [
                        r
                        for r in valid
                        if executions[r["trial_id"]].get("database_engine") == "sqlite"
                    ]
                    terminal_error = any(
                        e.get("database_engine") == "sqlite"
                        and e["outcome"] == "EXCEPTION"
                        and e.get("sqlite_errorcode")
                        in {
                            sqlite3.SQLITE_BUSY,
                            sqlite3.SQLITE_LOCKED,
                            sqlite3.SQLITE_FULL,
                        }
                        and not e["dependency_attempts"]
                        for e in executions.values()
                    )
                    if terminal_error:
                        faults.add(service)
                else:
                    terminal_error = False
                yes = bool(valid) or terminal_error
                if any(r["actual"] != r["expected"] for r in valid):
                    faults.add(service)
            all_complete = all_complete and yes
    scope = (
        "OBSERVED_SCOPE_FAULT"
        if faults
        else ("OBSERVED_SCOPE_CLEAN" if all_complete else "OBSERVED_SCOPE_INCOMPLETE")
    )
    return (
        sorted(faults),
        "RECOMMEND_RECOVERY" if faults else "ABSTAIN",
        scope,
        all_complete,
    )


def evaluate(frozen):
    from backend.investigator.adaptive_robust import run_robust_adaptive_investigation
    from backend.investigator.causal_engine import analyze_operational_evidence

    p = plan()
    if (
        frozen["protocol_sha256"] != CONTRACT_SHA
        or digest(frozen["cases"]) != frozen["cases_sha256"]
        or [(r["case"], r["truth"]) for r in frozen["cases"]]
        != [(r[0], r[-1]) for r in p["cases"]]
    ):
        raise ValueError("frozen inputs changed")
    costs = p["authorized_probes"]
    budget = p["budget"]
    required = {
        kind: tuple((s, op, operator, tuple(v)) for s, op, operator, v in cells)
        for kind, cells in p["required_probes"].items()
    }
    roster = {
        kind: tuple(
            (s, source, version, target, tuple(m))
            for s, source, version, target, m in cells
        )
        for kind, cells in p["observation_roster"].items()
    }
    supported = inspect.signature(run_robust_adaptive_investigation).parameters
    lanes = {
        "default": [],
        "functional": [],
        "diversified": [],
        "required": [],
        "fixed_scope": [],
        "fixed_trace": [],
        "fixed_heuristic": [],
    }
    if "observation_roster" in supported:
        lanes["roster"] = []
    blocked_lanes = {}
    for c in frozen["cases"]:
        ts = datetime.fromisoformat(c["observed_at"])
        records = normalize(c["records"], ts)
        choices = {k: [r for r in records if r.source_kind == k] for k in costs}
        for name in lanes:
            if name in blocked_lanes:
                continue
            scope = None
            complete = None
            start = time.perf_counter_ns()
            report = None
            if name.startswith("fixed"):
                chosen = p["fixed_trace"] if name == "fixed_trace" else p["fixed_scope"]
                cost = sum(costs[k] for k in chosen)
                if name == "fixed_heuristic":
                    roots, decision, scope, complete = fixed_scope_check(
                        [r for r in c["records"] if r["kind"] in chosen], p
                    )
                else:
                    report = analyze_operational_evidence(
                        [r for r in records if r.source_kind in chosen], now=ts
                    )
            else:
                opts = (
                    {"functional_cross_check": True}
                    if name == "functional"
                    else {"diversified_cross_check": True}
                    if name == "diversified"
                    else {"required_probes": required}
                    if name == "required"
                    else {"required_probes": required, "observation_roster": roster}
                    if name == "roster"
                    else {}
                )
                try:
                    r = run_robust_adaptive_investigation(
                        available_probes=choices,
                        probe_costs=costs,
                        now=ts,
                        **budget,
                        **opts,
                    )
                except ValueError as exc:
                    # Old supported declaration schema may lack newly measured
                    # operators. Preserve exact rejection, never score partial lanes.
                    if name not in {"required", "roster"}:
                        raise
                    blocked_lanes[name] = {
                        "error": str(exc),
                        "completed_cases_before_rejection": len(lanes[name]),
                    }
                    continue
                report = r["report"]
                chosen = r["probed_kinds"]
                cost = r["probe_cost_units"]
            if report:
                roots = sorted({r["service"] for r in report.root_causes})
                decision = report.decision
                scope = report.evidence_summary.get("observation_roster_status")
                complete = report.evidence_summary.get("observation_roster_complete")
            lanes[name].append(
                {
                    "case": c["case"],
                    "truth": c["truth"],
                    "roots": roots,
                    "decision": decision,
                    "observation_roster_status": scope,
                    "observation_roster_complete": complete,
                    "selected": list(chosen),
                    "cost_units": cost,
                    "ms": (time.perf_counter_ns() - start) / 1e6,
                }
            )
    scope_missing = {
        name
        for name, _, omitted, _ in p["cases"]
        if any(
            [service, kind] in omitted
            for kind, cells in p["observation_roster"].items()
            for service, *_ in cells
        )
    }
    summary = {}
    for name, rows in lanes.items():
        if name in blocked_lanes:
            continue
        # Raw exact verdicts remain visible but must not count as qualified clean.
        summary[name] = {
            **summarize(rows),
            "fault_exact": sum(
                bool(r["truth"])
                and set(r["roots"]) == set(r["truth"])
                and r["decision"] != "ABSTAIN"
                for r in rows
            ),
            "scoped_fault_exact": sum(
                bool(r["truth"])
                and set(r["roots"]) == set(r["truth"])
                and r["observation_roster_status"] == "OBSERVED_SCOPE_FAULT"
                for r in rows
            ),
            "verified_scope_clean": sum(
                not r["truth"]
                and r["case"] not in scope_missing
                and r["observation_roster_status"] == "OBSERVED_SCOPE_CLEAN"
                and r["observation_roster_complete"] is True
                for r in rows
            ),
            "false_scope_clean": sum(
                (bool(r["truth"]) or r["case"] in scope_missing)
                and r["observation_roster_status"] == "OBSERVED_SCOPE_CLEAN"
                for r in rows
            ),
            "raw_fault_false_healthy": sum(
                bool(r["truth"]) and r["decision"] == "NO_FAULT_CONFIRMED" for r in rows
            ),
            "raw_incomplete_clear": sum(
                not r["truth"]
                and r["case"] in scope_missing
                and r["decision"] == "NO_FAULT_CONFIRMED"
                for r in rows
            ),
            "raw_false_healthy": sum(
                (bool(r["truth"]) or r["case"] in scope_missing)
                and r["decision"] == "NO_FAULT_CONFIRMED"
                for r in rows
            ),
            "cost_total": sum(r["cost_units"] for r in rows),
            "reads_total": sum(len(r["selected"]) for r in rows),
            "max_cost": max(r["cost_units"] for r in rows),
        }
    return {
        "protocol_sha256": CONTRACT_SHA,
        "cases_sha256": frozen["cases_sha256"],
        "predictions": lanes,
        "summary": summary,
        "blocked_lanes": blocked_lanes,
        "clean_complete_controls": sum(
            not truth and name not in scope_missing for name, _, _, truth in p["cases"]
        ),
        "fault_cases": sum(bool(r[-1]) for r in p["cases"]),
        "missing_required_cell_cases": len(scope_missing),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture", "score"))
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if args.mode == "capture":
        result = acquire()
        dest = args.input
    elif args.output:
        result = evaluate(json.loads(args.input.read_text(encoding="utf-8")))
        dest = args.output
    else:
        parser.error("score needs input and output")
    dest.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(
        json.dumps(
            result.get(
                "summary",
                {
                    "cases": len(result.get("cases", [])),
                    "sha256": result["cases_sha256"],
                },
            )
        )
    )


if __name__ == "__main__":
    main()
