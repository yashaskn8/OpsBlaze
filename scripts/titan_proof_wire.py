"""Disclosed actual loopback evidence-proofs workload; no external targets."""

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

CONTRACT = Path(__file__).with_name("titan_proof_wire_contract.json")
CONTRACT_SHA = "75bbeadf05757fb951ae4d9428c69277493adafd8d34d529a75f56d2c4b8b6db"
VERSION = "proof-wire-v1"
REVISION = "proof-fixture-v1"


def plan():
    raw = CONTRACT.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != CONTRACT_SHA:
        raise ValueError("frozen scope changed")
    return json.loads(raw)


def exact(operator, v):
    # Independent authored integer reference. Never call production verifier.
    if operator == "dot_product":
        return sum(q * p for q, p in zip(v[::2], v[1::2], strict=True))
    if operator == "quotient_trunc":
        a, b = v
        return (-1 if (a < 0) != (b < 0) else 1) * (abs(a) // abs(b))
    if operator == "minimum":
        return min(v)
    if operator == "identity":
        return v[0]
    raise ValueError(operator)


class RejectedResult(Exception):
    pass


class DependencyFailure(Exception):
    def __init__(self, children):
        self.children = children
        super().__init__("actual failed child result")


def capture_case(name, profile, changes, omitted, spec):
    leaves = spec["profiles"][profile]["active_leaves"]
    hidden = {tuple(x) for x in omitted}
    trace_rows = []
    trial_rows = []
    queue_samples = []
    db_samples = []
    health = {}
    start_wall = time.perf_counter_ns()
    slot = queue.Queue(1)
    if changes.get("mail_queue") == "full":
        slot.put_nowait("occupied")

    def clock():
        return time.perf_counter_ns() - start_wall

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "stock.sqlite"
        owner = None
        if "stock" in leaves:
            owner = sqlite3.connect(path, timeout=0)
            owner.execute("PRAGMA journal_mode=WAL")
            owner.execute("create table stock(qty integer)")
            owner.executemany(
                "insert into stock values (?)",
                [(x,) for x in spec["operators"]["stock"][2]],
            )
            owner.commit()
            if changes.get("stock") == "locked":
                owner.execute("BEGIN IMMEDIATE")
        server = None

        def call(service, trace, parent=None, operands=None, *, liveness=False):
            connection = HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=5
            )
            try:
                headers = {"x-trace": trace}
                if parent is not None:
                    headers["x-parent"] = parent
                if operands is not None:
                    headers["x-operands"] = json.dumps(operands)
                connection.request(
                    "GET",
                    ("/health/" if liveness else "/op/") + service,
                    headers=headers,
                )
                response = connection.getresponse()
                return (
                    response.status,
                    response.getheader("x-span"),
                    json.loads(response.read()),
                )
            finally:
                connection.close()

        def run_operation(service, operands, scope):
            if service == "gateway":
                children = []
                for child in leaves:
                    result = call(
                        child,
                        scope["trace"],
                        scope["span"],
                        spec["operators"][child][2],
                    )
                    children.append(result)
                    scope["children"].append(result[1])
                bad = [span_id for status, span_id, _ in children if status >= 400]
                if bad:
                    raise DependencyFailure(bad)
                return sum(body["value"] for _, _, body in children)
            op, operator, _ = spec["operators"][service]
            bound = service in ("invoice", "refund")
            tid = uuid4().hex if bound else scope["span"]
            begin = clock()
            error = None
            try:
                if service == "stock":
                    db = sqlite3.connect(path, timeout=spec["native_timeout_ms"] / 1000)
                    qbegin = clock()
                    qerr = None
                    try:
                        with db:
                            db.execute("BEGIN IMMEDIATE")
                            operands = [
                                r[0]
                                for r in db.execute(
                                    "select qty from stock order by rowid"
                                )
                            ]
                            query = (
                                "SELECT MAX(qty) FROM stock"
                                if changes.get(service) == "wrong"
                                else "SELECT MIN(qty) FROM stock"
                            )
                            actual = db.execute(query).fetchone()[0]
                    except sqlite3.OperationalError as exc:
                        qerr = exc.sqlite_errorcode
                        raise
                    finally:
                        db_samples.append(
                            {"elapsed_ns": clock() - qbegin, "code": qerr}
                        )
                        db.close()
                elif service == "mail_queue":
                    qbegin = clock()
                    depth = slot.qsize()
                    blocked = slot.full()
                    failed = False
                    try:
                        slot.put("dispatch", timeout=spec["native_timeout_ms"] / 1000)
                    except queue.Full:
                        failed = True
                        raise
                    finally:
                        queue_samples.append(
                            {
                                "depth": depth,
                                "blocked": blocked,
                                "failed": failed,
                                "elapsed_ns": clock() - qbegin,
                            }
                        )
                    slot.get_nowait()
                    actual = 1
                elif service == "invoice":
                    # Actually compute measured ordered pairs; planted local
                    # defect pairs quantities with reverse-order prices.
                    q, p = operands[::2], operands[1::2]
                    if changes.get(service) == "wrong":
                        p = list(reversed(p))
                    actual = sum(a * b for a, b in zip(q, p, strict=True))
                elif service == "refund":
                    a, b = operands
                    actual = (
                        a // b
                        if changes.get(service) == "wrong"
                        else (-1 if (a < 0) != (b < 0) else 1) * (abs(a) // abs(b))
                    )
                else:
                    raise AssertionError("Unknown leaf")
            except (sqlite3.OperationalError, queue.Full) as exc:
                error = exc
                actual = None
            end = clock()
            execution = {
                "trial_id": tid,
                "operation": op,
                "outcome": "RETURNED" if error is None else "EXCEPTION",
                "dependency_attempts": [],
            }
            functional = None
            if error is None:
                functional = {
                    "trial_id": tid,
                    "operation": op,
                    "expected": exact(operator, operands),
                    "actual": actual,
                    "equality_contract": {"operator": operator, "operands": operands},
                }
                execution.update(expected=functional["expected"], actual=actual)
                if bound:
                    enclosing = {
                        "trace_id": scope["trace"],
                        "span_id": scope["span"],
                        "started_ns": begin,
                        "ended_ns": end,
                    }
                    functional["enclosing_span"] = enclosing
                    execution["enclosing_span"] = enclosing
            else:
                execution["exception_type"] = type(error).__name__
            if service == "stock":
                execution["database_engine"] = "sqlite"
                execution["sqlite_operation"] = op
                if error is not None:
                    execution["sqlite_errorcode"] = error.sqlite_errorcode
            trial_rows.append(
                {"service": service, "functional": functional, "execution": execution}
            )
            if error is not None:
                raise error
            if bound and functional["actual"] != functional["expected"]:
                # Pure inner calculation completed. Independent outer guard
                # rejects the actual wrong result; transport failure not an
                # arithmetic return outcome.
                raise RejectedResult()
            return actual

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                service = self.path.rsplit("/", 1)[-1]
                if self.path.startswith("/health/"):
                    body = b'{"alive":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                span = uuid4().hex
                trace = self.headers["x-trace"]
                parent = self.headers.get("x-parent")
                begin = clock()
                scope = {"trace": trace, "span": span, "children": []}
                failed = []
                value = None
                try:
                    value = run_operation(
                        service, json.loads(self.headers.get("x-operands", "[]")), scope
                    )
                    status, outcome = 200, "success"
                except RejectedResult:
                    status, outcome = 503, "other_failure"
                except DependencyFailure as exc:
                    status, outcome = 503, "dependency_rejection"
                    failed = exc.children
                except (sqlite3.OperationalError, queue.Full):
                    status, outcome = 503, "local_exception"
                trace_rows.append(
                    {
                        "trace_id": trace,
                        "span_id": span,
                        "parent_span_id": parent,
                        "service": service,
                        "started_ns": begin,
                        "ended_ns": clock(),
                        "status_code": status,
                        "outcome": outcome,
                        "child_span_ids": scope["children"],
                        "failed_dependency_span_ids": failed,
                        "contract_violations": 0,
                    }
                )
                raw = json.dumps(
                    {"value": value} if status == 200 else {"error": "rejected"}
                ).encode()
                self.send_response(status)
                self.send_header("x-span", span)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        worker.start()
        try:
            for _ in range(spec["requests"]):
                call("gateway", uuid4().hex)
            for service in ["gateway", *leaves]:
                status, _, body = call(service, uuid4().hex, liveness=True)
                health[service] = {
                    "status_code": status,
                    "healthy": status == 200 and body.get("alive") is True,
                    "probe_scope": "process_liveness",
                }
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)
            if owner is not None:
                owner.close()
    if len(trace_rows) != spec["requests"] * (1 + len(leaves)) or len(
        trial_rows
    ) != spec["requests"] * len(leaves):
        raise RuntimeError("incomplete actual local capture")
    records = []

    def add(kind, svc, payload):
        records.append(
            observation(kind, svc, {}, "MISSING")
            if (svc, kind) in hidden
            else observation(kind, svc, payload)
        )

    for svc in ["gateway", *leaves]:
        add("service_health", svc, health[svc])
        if svc == "gateway":
            continue
        selected = [r for r in trial_rows if r["service"] == svc]
        execution = [r["execution"] for r in selected]
        functional = [r["functional"] for r in selected if r["functional"] is not None]
        metrics = {
            "anomalous": False,
            "max_shift_score": 0,
            "attempted_sample_count": len(execution),
            "completed_sample_count": len(functional),
            "functional_observations": functional,
            "execution_observations": execution,
            "contract_failures": sum(r["actual"] != r["expected"] for r in functional),
        }
        add("timeseries_metrics", svc, metrics)
        logs = Counter(
            (
                "sqlite_lock"
                if r.get("sqlite_errorcode") == sqlite3.SQLITE_BUSY
                else r.get("exception_type", "error")
            )
            for r in execution
            if r["outcome"] == "EXCEPTION"
        )
        add(
            "application_logs",
            svc,
            {
                "total_lines": len(execution),
                "error_count": sum(logs.values()),
                "error_ratio": sum(logs.values()) / len(execution),
                "error_categories": dict(logs),
            },
        )
        if svc == "stock":
            add(
                "runtime_diagnostics",
                svc,
                {
                    **metrics,
                    "process_running": True,
                    "schema_present": True,
                    "database_engine": "sqlite",
                    "sqlite_errorcodes": [
                        r["code"] for r in db_samples if r["code"] is not None
                    ],
                    "database_attempt_count": len(db_samples),
                    "database_elapsed_ms": statistics.median(
                        r["elapsed_ns"] for r in db_samples
                    )
                    / 1e6,
                },
            )
        if svc == "mail_queue":
            add(
                "resource_queue_metrics",
                svc,
                {
                    "saturated": all(r["blocked"] for r in queue_samples),
                    "queue_depth": max(r["depth"] for r in queue_samples),
                    "queue_capacity": slot.maxsize,
                    "blocked_enqueue_count": sum(r["blocked"] for r in queue_samples),
                    "failed_enqueue_count": sum(r["failed"] for r in queue_samples),
                    "enqueue_attempt_count": len(queue_samples),
                    "queue_wait_ms": statistics.median(
                        r["elapsed_ns"] for r in queue_samples
                    )
                    / 1e6,
                    "pool_utilization": float(
                        max(r["depth"] for r in queue_samples) / slot.maxsize
                    ),
                },
            )
    add(
        "service_dependencies",
        "gateway",
        {"edges": [["gateway", leaf] for leaf in leaves]},
    )
    if ("gateway", "distributed_traces") in hidden:
        add("distributed_traces", "gateway", {})
    else:
        for trace in sorted({r["trace_id"] for r in trace_rows}):
            captured = [r for r in trace_rows if r["trace_id"] == trace]
            edge_stats = {
                "gateway->" + r["service"]: {
                    "calls": 1,
                    "errors": int(r["status_code"] >= 400),
                }
                for r in captured
                if r["service"] != "gateway"
            }
            add(
                "distributed_traces",
                "gateway",
                {
                    "spans": captured,
                    "edges": [["gateway", leaf] for leaf in leaves],
                    "edge_stats": edge_stats,
                },
            )
    return {
        "case": name,
        "profile": profile,
        "records": records,
        "observed_at": datetime.now(UTC).isoformat(),
        "business_spans": len(trace_rows),
        "liveness_requests": len(health),
    }


def acquire():
    spec = plan()
    cases = []
    for name, profile, changes, omitted, truth in spec["cases"]:
        row = capture_case(name, profile, changes, omitted, spec)
        row["truth"] = truth
        cases.append(row)
    return {
        "protocol_sha256": CONTRACT_SHA,
        "cases": cases,
        "cases_sha256": digest(cases),
    }


def normalize(records, profile, at):
    from backend.investigator.evidence_model import build_evidence_record
    from backend.probes.read_only_collectors import collect_request_trace_evidence

    result = []
    for i, row in enumerate(records):
        svc = row["target"]
        kind = row["kind"]
        payload = row["payload"]
        source = (
            "ops.runtime" if kind == "runtime_diagnostics" else f"proof:{kind}:{svc}"
        )
        if kind == "distributed_traces":
            source = f"proof:{profile}:registered_trace"
            if row["availability"] == "OBSERVED":
                result.append(
                    collect_request_trace_evidence(
                        svc,
                        payload["spans"],
                        source_id=source,
                        observed_at=at,
                        ingested_at=at,
                    )
                )
                # Compact summary belongs to a distinct normalized source,
                # not a fabricated second detailed trace witness.
                payload = {k: v for k, v in payload.items() if k != "spans"}
                source = f"compact:{profile}:{i}"
        result.append(
            build_evidence_record(
                source_kind=kind,
                target_service=svc,
                source_id=source,
                source_version=VERSION,
                target_version=REVISION,
                observed_at=at,
                ingested_at=at,
                evidence_id=f"e-{i}",
                payload=payload,
                availability=row["availability"],
            )
        )
    return result


def fixed_scope(records, cfg):
    """Predeclared transparent fixed-policy scope comparator, no model inputs."""
    mapped = {
        (r["kind"], r["target"]): r
        for r in records
        if r["kind"] != "distributed_traces"
    }
    traces = {
        s["span_id"]: s
        for r in records
        if r["kind"] == "distributed_traces" and r["availability"] == "OBSERVED"
        for s in r["payload"]["spans"]
    }
    required = {
        s: (op, operator, v)
        for s, op, operator, v in cfg["required_probes"]["timeseries_metrics"]
    }
    bound_cells = {cell[0] for _, cell, _ in cfg["observation_proof_dependencies"]}
    roots = set()
    complete = True
    for kind, cells in cfg["observation_roster"].items():
        for service, *_, measurement in cells:
            row = mapped.get((kind, service))
            m = measurement[0]
            if row is None or row["availability"] != "OBSERVED":
                complete = False
                continue
            payload = row["payload"]
            if m == "transport_health":
                valid = (
                    payload.get("status_code") == 200 and payload.get("healthy") is True
                )
            elif m == "queue_admission":
                valid = (
                    0
                    <= payload["failed_enqueue_count"]
                    <= payload["blocked_enqueue_count"]
                    <= payload["enqueue_attempt_count"]
                    and payload["enqueue_attempt_count"] > 0
                    and 0 <= payload["queue_depth"] <= payload["queue_capacity"]
                )
                if valid and payload["failed_enqueue_count"] > 0:
                    roots.add(service)
            else:
                operation, operator, operands = required[service]
                executions = {
                    r["trial_id"]: r
                    for r in payload.get("execution_observations", [])
                    if r["operation"] == operation
                }
                valid_rows = []
                for sample in payload.get("functional_observations", []):
                    e = executions.get(sample["trial_id"])
                    if (
                        not e
                        or e["outcome"] != "RETURNED"
                        or e["dependency_attempts"]
                        or sample["operation"] != operation
                        or (
                            sample["equality_contract"]
                            != {"operator": operator, "operands": operands}
                            or sample["expected"] != exact(operator, operands)
                        )
                    ):
                        continue
                    if service in bound_cells:
                        bound = sample.get("enclosing_span", {})
                        wrapper = traces.get(bound.get("span_id"))
                        if (
                            e.get("enclosing_span") != bound
                            or not wrapper
                            or wrapper["service"] != service
                            or wrapper["trace_id"] != bound["trace_id"]
                            or sample["trial_id"] == wrapper["span_id"]
                            or not wrapper["started_ns"]
                            <= bound["started_ns"]
                            <= bound["ended_ns"]
                            <= wrapper["ended_ns"]
                        ):
                            continue
                    if m == "sqlite_terminal" and e.get("database_engine") != "sqlite":
                        continue
                    valid_rows.append(sample)
                terminal = m == "sqlite_terminal" and any(
                    e.get("database_engine") == "sqlite"
                    and e["outcome"] == "EXCEPTION"
                    and e.get("sqlite_errorcode")
                    in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_FULL)
                    and not e["dependency_attempts"]
                    for e in executions.values()
                )
                valid = bool(valid_rows) or terminal
                if terminal or any(r["actual"] != r["expected"] for r in valid_rows):
                    roots.add(service)
            complete = complete and valid
    scope = (
        "OBSERVED_SCOPE_FAULT"
        if roots
        else ("OBSERVED_SCOPE_CLEAN" if complete else "OBSERVED_SCOPE_INCOMPLETE")
    )
    return sorted(roots), "RECOMMEND_RECOVERY" if roots else "ABSTAIN", scope, complete


def evaluate(frozen):
    from backend.investigator.adaptive_robust import run_robust_adaptive_investigation

    p = plan()
    if (
        frozen["protocol_sha256"] != CONTRACT_SHA
        or digest(frozen["cases"]) != frozen["cases_sha256"]
        or [(x["case"], x["profile"], x["truth"]) for x in frozen["cases"]]
        != [(r[0], r[1], r[-1]) for r in p["cases"]]
    ):
        raise ValueError("frozen input changed")
    costs = p["authorized_probes"]
    budget = p["budget"]
    supported = inspect.signature(run_robust_adaptive_investigation).parameters
    lanes = {
        "default": [],
        "diversified": [],
        "roster": [],
        "fixed_proof": [],
        "fixed_typed": [],
    }
    if "observation_proof_dependencies" in supported:
        lanes["proof_aware"] = []
    blocked = {}
    for c in frozen["cases"]:
        ts = datetime.fromisoformat(c["observed_at"])
        cfg = p["profiles"][c["profile"]]
        records = normalize(c["records"], c["profile"], ts)
        available = {k: [r for r in records if r.source_kind == k] for k in costs}
        required = {
            kind: tuple((s, op, operator, tuple(v)) for s, op, operator, v in cells)
            for kind, cells in cfg["required_probes"].items()
        }
        roster = {
            kind: tuple(
                (s, source, version, rev, tuple(measure))
                for s, source, version, rev, measure in cells
            )
            for kind, cells in cfg["observation_roster"].items()
        }
        dependencies = tuple(
            (kind, (cell[0], cell[1], cell[2], cell[3], tuple(cell[4])), tuple(trace))
            for kind, cell, trace in cfg["observation_proof_dependencies"]
        )
        for name in lanes:
            begin = time.perf_counter_ns()
            scope = None
            complete = None
            if name.startswith("fixed"):
                chosen = cfg[name]
                cost = sum(costs[k] for k in chosen)
                roots, decision, scope, complete = fixed_scope(
                    [r for r in c["records"] if r["kind"] in chosen], cfg
                )
            else:
                opts = (
                    {"diversified_cross_check": True} if name == "diversified" else {}
                )
                if name in {"roster", "proof_aware"}:
                    opts = {"required_probes": required, "observation_roster": roster}
                if name == "proof_aware":
                    opts["observation_proof_dependencies"] = dependencies
                try:
                    result = run_robust_adaptive_investigation(
                        available_probes=available,
                        probe_costs=costs,
                        now=ts,
                        **budget,
                        **opts,
                    )
                except ValueError as exc:
                    if name not in {"roster", "proof_aware"}:
                        raise
                    blocked.setdefault(name, []).append(
                        {"case": c["case"], "profile": c["profile"], "error": str(exc)}
                    )
                    continue
                report = result["report"]
                roots = sorted({r["service"] for r in report.root_causes})
                decision = report.decision
                scope = report.evidence_summary.get("observation_roster_status")
                complete = report.evidence_summary.get("observation_roster_complete")
                chosen = result["probed_kinds"]
                cost = result["probe_cost_units"]
            lanes[name].append(
                {
                    "case": c["case"],
                    "profile": c["profile"],
                    "truth": c["truth"],
                    "roots": roots,
                    "decision": decision,
                    "scope_status": scope,
                    "scope_complete": complete,
                    "probes": list(chosen),
                    "cost": cost,
                    "ms": (time.perf_counter_ns() - begin) / 1e6,
                }
            )
    incomplete = set()
    for name, profile, _, omitted, _ in p["cases"]:
        cfg = p["profiles"][profile]
        kinds = set(cfg["observation_roster"]) | (
            {"distributed_traces"} if cfg["observation_proof_dependencies"] else set()
        )
        if (
            sum(costs[k] for k in kinds) > budget["max_cost_units"]
            or len(kinds) > budget["max_probes"]
            or any(
                [svc, kind] in omitted
                for kind, cells in cfg["observation_roster"].items()
                for svc, *_ in cells
            )
            or (
                cfg["observation_proof_dependencies"]
                and ["gateway", "distributed_traces"] in omitted
            )
        ):
            incomplete.add(name)
    totals = {}
    for name, rows in lanes.items():
        if name in blocked:
            # Keep completed subset as explicitly partial; never conflate it with full cohort.
            continue
        totals[name] = {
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
                and r["scope_status"] == "OBSERVED_SCOPE_FAULT"
                for r in rows
            ),
            "verified_scope_clean": sum(
                not r["truth"]
                and r["case"] not in incomplete
                and r["scope_status"] == "OBSERVED_SCOPE_CLEAN"
                and r["scope_complete"] is True
                for r in rows
            ),
            "false_scope_clean": sum(
                (bool(r["truth"]) or r["case"] in incomplete)
                and r["scope_status"] == "OBSERVED_SCOPE_CLEAN"
                for r in rows
            ),
            "raw_false_or_incomplete_clear": sum(
                (bool(r["truth"]) or r["case"] in incomplete)
                and r["decision"] == "NO_FAULT_CONFIRMED"
                for r in rows
            ),
            "cost_total": sum(r["cost"] for r in rows),
            "reads": sum(len(r["probes"]) for r in rows),
            "max_cost": max(r["cost"] for r in rows),
        }
    return {
        "protocol_sha256": CONTRACT_SHA,
        "cases_sha256": frozen["cases_sha256"],
        "predictions": lanes,
        "blocked_lanes": blocked,
        "summary": totals,
        "fault_cases": sum(bool(r[-1]) for r in p["cases"]),
        "complete_clean_controls": sum(
            not r[-1] and r[0] not in incomplete for r in p["cases"]
        ),
        "unavailable_or_infeasible_cases": len(incomplete),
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
        parser.error("score needs two paths")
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
