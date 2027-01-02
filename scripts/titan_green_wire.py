"""Reproducible local TCP service workload; development-only diagnostic qualification."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import sqlite3
import statistics
import tempfile
import threading
import time
from uuid import uuid4

from scripts.titan_inner_workload import collector_input, comparator, _exclusive
from scripts.titan_local_workload import digest, observation, summarize

CONTRACT = Path(__file__).with_name("titan_green_wire_contract.json")
CONTRACT_SHA = "f6646baebe75d3c0927ef12967d019659d937f0e345df23084de1a5ec761a2c6"
UNITS = 5


def plan():
    raw = CONTRACT.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != CONTRACT_SHA:
        raise ValueError("Frozen contract changed")
    return json.loads(raw)


class DependencyFailure(Exception):
    def __init__(self, children):
        super().__init__("Observed dependency result rejected")
        self.children = children


class ResultRejected(Exception):
    pass


def acquire_case(name, changes, hidden_trace, hidden_probes, spec):
    spans = []
    inner = []
    queue_samples = []
    db_samples = []
    liveness = {}
    origin = time.perf_counter_ns()
    missing = {tuple(r) for r in hidden_probes}
    slot = queue.Queue(maxsize=1)
    if changes.get("mail_queue") == "full":
        slot.put_nowait("occupied")

    def clock():
        return time.perf_counter_ns() - origin

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "orders.sqlite"
        writer = sqlite3.connect(path, timeout=0)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("create table orders(id integer primary key, amount integer)")
        writer.commit()
        if changes.get("storage") == "locked":
            writer.execute("BEGIN IMMEDIATE")
        server = None

        def wire_call(service, trace_id, parent_id):
            conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            try:
                headers = {"x-trace": trace_id}
                if parent_id is not None:
                    headers["x-parent"] = parent_id
                conn.request("GET", "/" + service, headers=headers)
                response = conn.getresponse()
                value = json.loads(response.read())
                return response.status, response.getheader("x-span"), value
            finally:
                conn.close()

        def operation(service, scope):
            def measured(op, operands, compute, *, operator="sum", reject=True):
                start = clock()
                actual = compute()
                end = clock()
                expected = sum(operands)
                item = {
                    "service": service,
                    "trial_id": uuid4().hex,
                    "operation": op,
                    "expected": expected,
                    "actual": actual,
                    "equality_contract": {"operator": operator, "operands": operands},
                    "enclosing_span": {
                        "trace_id": scope["trace_id"],
                        "span_id": scope["span_id"],
                        "started_ns": start,
                        "ended_ns": end,
                    },
                }
                inner.append(item)
                if reject and actual != expected:
                    raise ResultRejected()
                return actual

            def call(child):
                start = clock()
                status, span_id, value = wire_call(
                    child, scope["trace_id"], scope["span_id"]
                )
                scope["client_intervals"].append((start, clock()))
                scope["attempts"].append(
                    {
                        "call_id": uuid4().hex,
                        "service": child,
                        "attempts": [
                            {
                                "span_id": span_id,
                                "outcome": "RETURNED" if status < 400 else "FAILED",
                            }
                        ],
                    }
                )
                return status, span_id, value

            if service == "storage":
                # Actual committed value reflects a controlled ordinary application bug.
                # Independent main connection may hold a real WAL reserved write lock.
                def persist():
                    local = sqlite3.connect(
                        path, timeout=spec["database_busy_timeout_ms"] / 1000
                    )
                    start_ns = clock()
                    err = None
                    try:
                        with local:
                            return local.execute(
                                "insert into orders(amount) values (?) returning amount",
                                (UNITS + int(changes.get(service) == "wrong"),),
                            ).fetchone()[0]
                    except sqlite3.OperationalError as exc:
                        err = exc.sqlite_errorcode
                        raise
                    finally:
                        db_samples.append(
                            {"elapsed_ns": clock() - start_ns, "sqlite_errorcode": err}
                        )
                        local.close()

                return measured(
                    "persist_amount",
                    [UNITS],
                    persist,
                    operator="identity",
                    reject=False,
                )
            if service == "mail_queue":
                start = clock()
                depth = slot.qsize()
                blocked = slot.full()
                err = False
                try:
                    slot.put("job", timeout=spec["queue_timeout_ms"] / 1000)
                except queue.Full:
                    err = True
                    raise
                finally:
                    queue_samples.append(
                        {
                            "elapsed_ns": clock() - start,
                            "depth": depth,
                            "blocked": blocked,
                            "failed": err,
                        }
                    )
                slot.get_nowait()
                return measured("acknowledge", [1], lambda: 1, operator="identity")
            if service == "settle":
                values = [call("pricing"), call("dispatch"), call("audit")]
            elif service in {"pricing", "audit"}:
                values = [call("storage")]
            elif service == "dispatch":
                values = [call("mail_queue")]
            else:
                raise AssertionError("Unexpected service")
            rejected = [span_id for status, span_id, _ in values if status >= 400]
            if rejected:
                raise DependencyFailure(rejected)
            operands = [v["value"] for _, _, v in values] + [1]
            return measured(
                "sum_observed",
                operands,
                lambda: sum(operands) + int(changes.get(service) == "wrong"),
            )

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path.startswith("/health/"):
                    # A true liveness endpoint answers separately from the business
                    # operation; one does not imply the correctness of the other.
                    if self.path.split("/")[-1] not in {
                        v for edge in spec["graph"] for v in edge
                    }:
                        self.send_error(404)
                        return
                    body = b'{"alive":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                service = self.path.lstrip("/")
                span_id = uuid4().hex
                scope = {
                    "trace_id": self.headers["x-trace"],
                    "span_id": span_id,
                    "attempts": [],
                    "client_intervals": [],
                }
                start = clock()
                failed = []
                error = None
                sqlite_code = None
                value = None
                try:
                    value = operation(service, scope)
                    status, outcome = 200, "success"
                except ResultRejected:
                    status, outcome = 503, "other_failure"
                except DependencyFailure as exc:
                    status, outcome = 503, "dependency_rejection"
                    failed = exc.children
                except (sqlite3.OperationalError, queue.Full) as exc:
                    status, outcome = 503, "local_exception"
                    error = type(exc).__name__
                    sqlite_code = getattr(exc, "sqlite_errorcode", None)
                end = clock()
                span = {
                    "trace_id": scope["trace_id"],
                    "span_id": span_id,
                    "parent_span_id": self.headers.get("x-parent"),
                    "service": service,
                    "started_ns": start,
                    "ended_ns": end,
                    "status_code": status,
                    "outcome": outcome,
                    "failed_dependency_span_ids": failed,
                    "child_span_ids": [
                        a["span_id"]
                        for group in scope["attempts"]
                        for a in group["attempts"]
                    ],
                    "contract_violations": 0,
                    "budget_ms": spec["observed_operation_deadline_ms"],
                    "dependency_attempts": scope["attempts"],
                    "exception_type": error,
                    "sqlite_errorcode": sqlite_code,
                    "local_elapsed_ns": _exclusive(
                        start, end, scope["client_intervals"]
                    ),
                }
                spans.append(span)
                content = json.dumps(
                    {"value": value} if status == 200 else {"error": "operation failed"}
                ).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("x-span", span_id)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            for _ in range(spec["requests"]):
                wire_call("settle", uuid4().hex, None)
            for service in sorted({v for edge in spec["graph"] for v in edge}):
                connection = HTTPConnection(
                    "127.0.0.1", server.server_address[1], timeout=5
                )
                try:
                    connection.request("GET", "/health/" + service)
                    response = connection.getresponse()
                    body = json.loads(response.read())
                    liveness[service] = {
                        "status_code": response.status,
                        "healthy": response.status == 200 and body.get("alive") is True,
                        "probe_scope": "process_liveness",
                    }
                finally:
                    connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            writer.close()

    if len(spans) != spec["requests"] * 7 or len(liveness) != 6:
        raise RuntimeError(f"incomplete actual request acquisition: {len(spans)} spans")
    # Compact source and independently captured inner operations. No fault
    # injection labels or expected root set are provided to an analyzer.
    recs = []

    def add(kind, service, payload):
        recs.append(
            observation(kind, service, {}, "MISSING")
            if (service, kind) in missing
            else observation(kind, service, payload)
        )

    for service in sorted({s["service"] for s in spans}):
        events = [s for s in spans if s["service"] == service]
        own = [r for r in inner if r["service"] == service]
        add("service_health", service, liveness[service])
        counts = Counter(
            (
                "sqlite_lock"
                if s["sqlite_errorcode"] in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                else s["exception_type"] or "upstream"
                if s["outcome"] == "dependency_rejection"
                else s["exception_type"] or "result_rejected"
            )
            for s in events
            if s["status_code"] >= 400
        )
        add(
            "application_logs",
            service,
            {
                "error_count": sum(counts.values()),
                "total_lines": len(events),
                "error_ratio": sum(counts.values()) / len(events),
                "error_categories": dict(counts),
            },
        )
        functional = [{k: v for k, v in r.items() if k != "service"} for r in own]
        executions = [
            {
                "trial_id": r["trial_id"],
                "operation": r["operation"],
                "outcome": "RETURNED",
                "expected": r["expected"],
                "actual": r["actual"],
                "enclosing_span": r["enclosing_span"],
                "dependency_attempts": [],
            }
            for r in own
        ]
        covered = {r["enclosing_span"]["span_id"] for r in own}
        for span in events:
            if span["span_id"] in covered:
                continue
            row = {
                "trial_id": span["span_id"],
                "operation": "wrapper",
                "dependency_attempts": span["dependency_attempts"],
                "outcome": "EXCEPTION"
                if span["outcome"] == "local_exception"
                else "DEPENDENCY_FAILURE",
            }
            if span["exception_type"] is not None:
                row["exception_type"] = span["exception_type"]
            if span["sqlite_errorcode"] is not None:
                row["sqlite_errorcode"] = span["sqlite_errorcode"]
                row["database_engine"] = "sqlite"
                row["sqlite_operation"] = "INSERT"
            executions.append(row)
        # Measured wrapper elapsed excluding intervals of outbound calls.
        # It includes local wait/scheduling, not a physical CPU cause.
        med = statistics.median(s["local_elapsed_ns"] for s in events)
        local_bound = spec["observed_operation_deadline_ms"] * 1_000_000
        add(
            "timeseries_metrics",
            service,
            {
                "anomalous": med > local_bound,
                "max_shift_score": med / local_bound,
                "attempted_sample_count": len(executions),
                "completed_sample_count": len(functional),
                "functional_observations": functional,
                "execution_observations": executions,
                "contract_failures": sum(r["actual"] != r["expected"] for r in own),
                "median_local_elapsed_ns": med,
                "local_limit_ns": local_bound,
            },
        )
    add(
        "runtime_diagnostics",
        "storage",
        {
            "process_running": True,
            "schema_present": True,
            "database_engine": "sqlite",
            "database_operation": "insert_returning",
            "sqlite_busy_count": sum(
                r["sqlite_errorcode"] == sqlite3.SQLITE_BUSY for r in db_samples
            ),
            "sqlite_errorcodes": [
                r["sqlite_errorcode"]
                for r in db_samples
                if r["sqlite_errorcode"] is not None
            ],
            "database_attempt_count": len(db_samples),
            "database_wait_ms": statistics.median(r["elapsed_ns"] for r in db_samples)
            / 1e6,
        },
    )
    add(
        "resource_queue_metrics",
        "mail_queue",
        {
            "saturated": all(r["blocked"] for r in queue_samples),
            "queue_depth": max(r["depth"] for r in queue_samples),
            "queue_capacity": slot.maxsize,
            "blocked_enqueue_count": sum(r["blocked"] for r in queue_samples),
            "enqueue_attempt_count": len(queue_samples),
            "failed_enqueue_count": sum(r["failed"] for r in queue_samples),
            "queue_wait_ms": statistics.median(r["elapsed_ns"] for r in queue_samples)
            / 1e6,
            "pool_utilization": float(
                max(r["depth"] for r in queue_samples) / slot.maxsize
            ),
        },
    )
    add("service_dependencies", "settle", {"edges": spec["graph"]})
    allowed = {
        "trace_id",
        "span_id",
        "parent_span_id",
        "service",
        "started_ns",
        "ended_ns",
        "status_code",
        "outcome",
        "failed_dependency_span_ids",
        "child_span_ids",
        "contract_violations",
        "budget_ms",
    }
    visible = [
        {k: v for k, v in s.items() if k in allowed}
        for s in spans
        if s["service"] not in hidden_trace
    ]
    for trace in sorted({s["trace_id"] for s in visible}):
        rows = [s for s in visible if s["trace_id"] == trace]
        index = {s["span_id"]: s for s in rows}
        edges = {}
        for s in rows:
            parent = index.get(s["parent_span_id"])
            if parent is None:
                continue
            edge = (parent["service"], s["service"])
            v = edges.setdefault(edge, {"calls": 0, "errors": 0})
            v["calls"] += 1
            v["errors"] += int(s["status_code"] >= 400)
        add(
            "distributed_traces",
            "settle",
            {
                "spans": rows,
                "edges": sorted([list(x) for x in edges]),
                "edge_stats": {"->".join(k): v for k, v in edges.items()},
            },
        )
    return {
        "case": name,
        "records": recs,
        "observed_at": datetime.now(UTC).isoformat(),
        "request_spans": len(spans),
        "visible_spans": len(visible),
        "actual_liveness_requests": len(liveness),
        "available_probe_kinds": sorted(
            set(spec["authorized_probes"])
            - set(spec["unavailable_probe_kinds_by_case"].get(name, []))
        ),
    }


def acquire():
    spec = plan()
    cases = []
    start = time.perf_counter()
    for name, changes, trace_loss, probe_loss, truth in spec["cases"]:
        row = acquire_case(name, changes, trace_loss, probe_loss, spec)
        row["truth"] = truth
        cases.append(row)
    return {
        "protocol_sha256": CONTRACT_SHA,
        "cases_sha256": digest(cases),
        "cases": cases,
        "capture_wall_ms": 1000 * (time.perf_counter() - start),
    }


def evaluate(frozen):
    import inspect
    from backend.investigator.adaptive_robust import run_robust_adaptive_investigation
    from backend.investigator.causal_engine import analyze_operational_evidence

    if (
        frozen["protocol_sha256"] != CONTRACT_SHA
        or digest(frozen["cases"]) != frozen["cases_sha256"]
        or [(r["case"], r["truth"]) for r in frozen["cases"]]
        != [(q[0], q[-1]) for q in plan()["cases"]]
    ):
        raise ValueError("population or truth changed")
    spec = plan()
    costs = spec["authorized_probes"]
    budget = spec["adaptive_budget"]
    strategies = {
        k: []
        for k in (
            "full",
            "adaptive",
            "fixed_trace",
            "fixed_resource",
            "fixed_trace_heuristic",
            "fixed_resource_heuristic",
            "fixed_typed",
            "fixed_typed_heuristic",
        )
    }
    if (
        "functional_cross_check"
        in inspect.signature(run_robust_adaptive_investigation).parameters
    ):
        strategies["adaptive_cross_checked"] = []
    if (
        "diversified_cross_check"
        in inspect.signature(run_robust_adaptive_investigation).parameters
    ):
        strategies["adaptive_diversified"] = []
    for c in frozen["cases"]:
        ts = datetime.fromisoformat(c["observed_at"])
        allowed = set(costs) - set(
            spec["unavailable_probe_kinds_by_case"].get(c["case"], [])
        )
        assert sorted(allowed) == c["available_probe_kinds"]
        rows = collector_input([r for r in c["records"] if r["kind"] in allowed], ts)
        available = {
            k: [r for r in rows if r.source_kind == k] for k in sorted(allowed)
        }
        for name in strategies:
            start = time.perf_counter_ns()
            report = None
            if name in {"adaptive", "adaptive_cross_checked", "adaptive_diversified"}:
                opts = (
                    {"functional_cross_check": True}
                    if name == "adaptive_cross_checked"
                    else {}
                )
                if name == "adaptive_diversified":
                    opts = {"diversified_cross_check": True}
                result = run_robust_adaptive_investigation(
                    available_probes=available,
                    probe_costs=costs,
                    now=ts,
                    **budget,
                    **opts,
                )
                chosen = result["probed_kinds"]
                report = result["report"]
                cost = result["probe_cost_units"]
            elif name == "full":
                chosen = sorted(allowed)
                cost = sum(costs[k] for k in chosen)
                report = analyze_operational_evidence(rows, now=ts)
            else:
                lane = (
                    "fixed_trace"
                    if "trace" in name
                    else ("fixed_typed" if "typed" in name else "fixed_resource")
                )
                chosen = [k for k in spec[lane] if k in allowed]
                cost = sum(costs[k] for k in chosen)
                if name.endswith("_heuristic"):
                    selected = [r for r in c["records"] if r["kind"] in chosen]
                    roots, decision = comparator(
                        [r for r in selected if r["availability"] == "OBSERVED"]
                    )
                    sites = set(roots)
                    for r in selected:
                        if (
                            r["kind"] == "resource_queue_metrics"
                            and r["availability"] == "OBSERVED"
                        ):
                            metric = r["payload"]
                            if (
                                metric.get("saturated") is True
                                and metric.get("queue_depth")
                                == metric.get("queue_capacity")
                                and 0
                                < metric["failed_enqueue_count"]
                                <= metric["blocked_enqueue_count"]
                                <= metric["enqueue_attempt_count"]
                                and metric["queue_wait_ms"] > 0
                            ):
                                sites.add(r["target"])
                    roots = sorted(sites)
                    if roots:
                        decision = "RECOMMEND_RECOVERY"
                    elif any(r["availability"] != "OBSERVED" for r in selected):
                        decision = "ABSTAIN"
                else:
                    report = analyze_operational_evidence(
                        [r for r in rows if r.source_kind in chosen], now=ts
                    )
            if report is not None:
                roots = sorted({r["service"] for r in report.root_causes})
                decision = report.decision
            strategies[name].append(
                {
                    "case": c["case"],
                    "truth": c["truth"],
                    "roots": roots,
                    "decision": decision,
                    "probes": list(chosen),
                    "cost_units": cost,
                    "ms": (time.perf_counter_ns() - start) / 1e6,
                    **(
                        {
                            "functional_crosscheck_observed_scope_complete": report.evidence_summary.get(
                                "functional_crosscheck_observed_scope_complete"
                            ),
                            "diversified_crosscheck_observed_scope_complete": report.evidence_summary.get(
                                "diversified_crosscheck_observed_scope_complete"
                            ),
                            "diversified_paid_scope_status": [
                                {
                                    "kind": item["kind"],
                                    "status": item["status"],
                                    "unobserved_health_service_count": len(
                                        item.get("unobserved_health_services", [])
                                    ),
                                }
                                for item in report.evidence_summary.get(
                                    "diversified_crosscheck_observations", []
                                )
                            ],
                            "functional_operation_roster_complete": report.evidence_summary.get(
                                "functional_operation_roster_complete"
                            ),
                            "root_set_complete": report.evidence_summary.get(
                                "root_set_complete"
                            ),
                            "functional_observation_status_counts": dict(
                                Counter(
                                    x["status"]
                                    for x in report.evidence_summary.get(
                                        "functional_crosscheck_observations", []
                                    )
                                )
                            ),
                        }
                        if report is not None
                        and name in {"adaptive_cross_checked", "adaptive_diversified"}
                        else {}
                    ),
                    "reported_service_classes": sorted(
                        [r["service"], r["fault_class"]] for r in report.root_causes
                    )
                    if report
                    else [],
                }
            )
    return {
        "protocol_sha256": CONTRACT_SHA,
        "cases_sha256": frozen["cases_sha256"],
        "predictions": strategies,
        "summary": {
            k: {
                **summarize(v),
                "total_cost": sum(r["cost_units"] for r in v),
                "total_probe_reads": sum(len(r["probes"]) for r in v),
                "max_cost": max(r["cost_units"] for r in v),
                "false_healthy": sum(
                    bool(r["truth"]) and r["decision"] == "NO_FAULT_CONFIRMED"
                    for r in v
                ),
            }
            for k, v in strategies.items()
        },
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("capture", "score"))
    p.add_argument("input", type=Path)
    p.add_argument("output", type=Path, nargs="?")
    args = p.parse_args()
    if args.mode == "capture":
        result = acquire()
        dest = args.input
    elif args.output is not None:
        result = evaluate(json.loads(args.input.read_text(encoding="utf-8")))
        dest = args.output
    else:
        p.error("score needs capture and output path")
    dest.write_text(
        json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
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
