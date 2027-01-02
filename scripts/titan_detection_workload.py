"""Development fixture for genuine local nested ASGI request-origin observations.

All targets are disposable, in-process and owner-controlled. Returned samples
describe observations, not a claim of exhaustive telemetry. Ground-truth
intervention sites are private to the scorer, never included in evidence.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextvars import ContextVar
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import statistics
import time
from uuid import uuid4

import httpx
import sqlite3
import tempfile
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from scripts.titan_local_workload import digest, observation, summarize

PLAN = Path(__file__).with_name("titan_detection_workload_contract.json")
PLAN_SHA = "7b21ad516eff78ab9131edaa33ca03ecb6ce0ff538c1a541107d6627be904814"
INPUT_UNITS = 3


class DependencyFailure(Exception):
    """An enclosing operation rejected its actual dependency result."""

    def __init__(self, failed):
        self.failed = tuple(failed)
        super().__init__("upstream request failed")


def plan():
    raw = PLAN.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != PLAN_SHA:
        raise ValueError("Development contract changed")
    return json.loads(raw)


def _exclusive(start, end, intervals):
    own, last = end - start, start
    for left, right in sorted(intervals):
        left, right = max(last, left), min(right, end)
        if right > left:
            own -= right - left
            last = right
    return own


def _failed_responses(*responses):
    return [r.headers["x-span-id"] for r in responses if r.is_error]


async def capture_case(name, interventions, missing_traces, missing_probes, contract):
    timing = contract["observation_limits"]
    services = sorted({x for edge in contract["graph"] for x in edge})
    deadline_ns = timing["local_slo_ms"] * 1_000_000
    origin_ns = time.perf_counter_ns()
    spans = []
    active = ContextVar("tt_child_binder")
    storage = tempfile.TemporaryDirectory()
    db_path = Path(storage.name) / "fixture.sqlite"
    writer = sqlite3.connect(db_path, timeout=0)
    writer.execute("create table inventory(qty integer)")
    writer.execute(
        "insert into inventory values (?)",
        (INPUT_UNITS + int(interventions.get("vault") == "wrong"),),
    )
    writer.commit()
    if interventions.get("vault") == "locked":
        writer.execute("begin exclusive")
    queue = asyncio.Queue(maxsize=1)
    if interventions.get("quota") == "full":
        queue.put_nowait("occupied")

    client = None

    def now_ns():
        return time.perf_counter_ns() - origin_ns

    async def owned_call(service, retries=0):
        parent = active.get()
        group = {"call_id": uuid4().hex, "service": service, "attempts": []}
        parent["dependency_attempts"].append(group)
        for _ in range(retries + 1):
            start = now_ns()
            response = await client.get(
                "/" + service,
                params={"units": INPUT_UNITS},
                headers={
                    "x-trace-id": parent["trace_id"],
                    "x-parent-id": parent["span_id"],
                },
            )
            parent["client_intervals"].append((start, now_ns()))
            group["attempts"].append(
                {
                    "span_id": response.headers["x-span-id"],
                    "outcome": "FAILED" if response.is_error else "RETURNED",
                }
            )
            if not response.is_error:
                break
        return response

    async def local_step(service):
        mode = interventions.get(service)
        if mode == "slow":
            await asyncio.sleep(timing["local_delay_ms"] / 1000)
        if mode == "exception":
            raise ValueError("operation rejected")

    async def handler(service, units):
        if service == "vault":
            with sqlite3.connect(db_path, timeout=0) as db:
                value = db.execute("select qty from inventory").fetchone()[0]
            return value, {"operator": "identity", "operands": [units]}
        if service == "quota":
            await asyncio.wait_for(
                queue.put("lease"), timeout=timing["queue_timeout_ms"] / 1000
            )
            queue.get_nowait()
            return 2, {"operator": "identity", "operands": [2]}
        if service == "orders":
            children = [await owned_call("vault")]
            constant = 1
        elif service == "shipping":
            children = list(
                await asyncio.gather(owned_call("vault"), owned_call("quota"))
            )
            constant = 0
        elif service == "portal":
            children = list(
                await asyncio.gather(owned_call("orders"), owned_call("shipping"))
            )
            constant = 0
        else:
            raise AssertionError("Unknown fixture operation")
        await local_step(service)
        failed = _failed_responses(*children)
        if failed:
            raise DependencyFailure(failed)
        operands = [child.json()["value"] for child in children] + [constant]
        expected = sum(operands)
        return expected + int(interventions.get(service) == "wrong"), {
            "operator": "sum",
            "operands": operands,
        }

    def route(service):
        async def instrument(request):
            trace_id = request.headers["x-trace-id"]
            span_id = uuid4().hex
            parent_id = request.headers.get("x-parent-id")
            scope = {
                "trace_id": trace_id,
                "span_id": span_id,
                "dependency_attempts": [],
                "client_intervals": [],
            }
            token = active.set(scope)
            start = now_ns()
            exception_type = None
            sqlite_errorcode = None
            equality_contract = None
            failed_ids = []
            expected, actual = None, None
            try:
                actual, equality_contract = await handler(
                    service, int(request.query_params["units"])
                )
                expected = sum(equality_contract["operands"])
                outcome, status = "success", 200
            except DependencyFailure as exc:
                failed_ids = list(exc.failed)
                outcome, status = "dependency_rejection", 503
            except (ValueError, sqlite3.OperationalError, TimeoutError) as exc:
                exception_type = type(exc).__name__
                sqlite_errorcode = getattr(exc, "sqlite_errorcode", None)
                outcome, status = "local_exception", 503
            finally:
                end = now_ns()
                active.reset(token)
            spans.append(
                {
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "parent_span_id": parent_id,
                    "service": service,
                    "started_ns": start,
                    "ended_ns": end,
                    "status_code": status,
                    "outcome": outcome,
                    "failed_dependency_span_ids": failed_ids,
                    "child_span_ids": sorted(
                        a["span_id"]
                        for g in scope["dependency_attempts"]
                        for a in g["attempts"]
                    ),
                    "contract_violations": int(
                        actual is not None and actual != expected
                    ),
                    "budget_ms": timing["local_slo_ms"],
                    "expected": expected,
                    "actual": actual,
                    "equality_contract": equality_contract,
                    "sqlite_errorcode": sqlite_errorcode,
                    "own_elapsed_ns": _exclusive(start, end, scope["client_intervals"]),
                    "dependency_attempts": scope["dependency_attempts"],
                    "exception_type": exception_type,
                }
            )
            return JSONResponse(
                {"value": actual} if status == 200 else {"error": "operation failed"},
                status_code=status,
                headers={"x-span-id": span_id},
            )

        return Route("/" + service, instrument)

    try:
        app = Starlette(routes=[route(s) for s in services])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as transport:
            client = transport
            for _ in range(timing["requests"]):
                await client.get(
                    "/portal",
                    params={"units": INPUT_UNITS},
                    headers={"x-trace-id": uuid4().hex},
                )
    finally:
        writer.close()
        storage.cleanup()
    trace_visible = [s for s in spans if s["service"] not in missing_traces]
    probe_visible = [s for s in spans if s["service"] not in missing_probes]
    recs = []
    for svc in services:
        rows = [s for s in probe_visible if s["service"] == svc]
        if not rows:
            recs.append(observation("service_health", svc, {}, "MISSING"))
            continue
        successes = [s for s in rows if s["outcome"] == "success"]
        recs.append(
            observation(
                "service_health",
                svc,
                {
                    "status_code": rows[-1]["status_code"],
                    "healthy": rows[-1]["status_code"] == 200,
                },
            )
        )
        errors = Counter(
            s["exception_type"] or "upstream" for s in rows if s["outcome"] != "success"
        )
        # Both local exception and propagated result are direct observations,
        # but the second must not be treated as a local mechanism.
        recs.append(
            observation(
                "application_logs",
                svc,
                {
                    "total_lines": len(rows),
                    "error_count": sum(errors.values()),
                    "error_ratio": sum(errors.values()) / len(rows),
                    "error_categories": dict(errors),
                    "local_exception_count": sum(
                        s["outcome"] == "local_exception" for s in rows
                    ),
                    "propagated_error_count": sum(
                        s["outcome"] == "dependency_rejection" for s in rows
                    ),
                },
            )
        )
        functional = [
            {
                "trial_id": s["span_id"],
                "operation": "evaluate",
                "expected": s["expected"],
                "actual": s["actual"],
                "equality_contract": s["equality_contract"],
                "elapsed_ns": s["own_elapsed_ns"],
                "limit_ns": deadline_ns,
            }
            for s in successes
        ]
        executions = []
        for s in rows:
            exec_row = {
                "trial_id": s["span_id"],
                "operation": "evaluate",
                "outcome": {
                    "success": "RETURNED",
                    "local_exception": "EXCEPTION",
                    "dependency_rejection": "DEPENDENCY_FAILURE",
                }[s["outcome"]],
                "dependency_attempts": s["dependency_attempts"],
            }
            if s["exception_type"] is not None:
                exec_row["exception_type"] = s["exception_type"]
            if s["sqlite_errorcode"] is not None:
                exec_row["sqlite_errorcode"] = s["sqlite_errorcode"]
            if s["outcome"] == "success":
                exec_row.update(
                    expected=s["expected"],
                    actual=s["actual"],
                )
            executions.append(exec_row)
        med = statistics.median(s["own_elapsed_ns"] for s in rows)
        recs.append(
            observation(
                "timeseries_metrics",
                svc,
                {
                    "anomalous": med > deadline_ns,
                    "max_shift_score": med / deadline_ns,
                    "sample_count": len(rows),
                    "attempted_sample_count": len(rows),
                    "completed_sample_count": len(successes),
                    "contract_failures": sum(
                        s["contract_violations"] for s in successes
                    ),
                    "functional_observations": functional,
                    "execution_observations": executions,
                    "median_local_elapsed_ns": med,
                    "local_limit_ns": deadline_ns,
                },
            )
        )
    recs.append(
        observation("service_dependencies", "portal", {"edges": contract["graph"]})
    )
    # Derive topology summary only from actual parent-child observations.
    for trace in sorted({s["trace_id"] for s in trace_visible}):
        trace_rows = [
            {
                k: v
                for k, v in row.items()
                if k
                in {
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
            }
            for row in trace_visible
            if row["trace_id"] == trace
        ]
        # A cohort receipt preserves occurrence-level evidence and compact
        # edge summary. Counts are recomputed only for the selected trace.
        ids = {s["span_id"]: s for s in trace_rows}
        per_edge = {}
        for row in trace_rows:
            parent = ids.get(row["parent_span_id"])
            if parent is None:
                continue
            edge = (parent["service"], row["service"])
            stats = per_edge.setdefault(
                edge, {"calls": 0, "errors": 0, "max_latency_ms": 0.0}
            )
            stats["calls"] += 1
            stats["errors"] += int(row["status_code"] >= 500)
            stats["max_latency_ms"] = max(
                stats["max_latency_ms"], (row["ended_ns"] - row["started_ns"]) / 1e6
            )
        recs.append(
            observation(
                "distributed_traces",
                "portal",
                {
                    "edges": sorted([list(e) for e in per_edge]),
                    "edge_stats": {"->".join(e): v for e, v in per_edge.items()},
                    "spans": trace_rows,
                },
            )
        )
    return {
        "name": name,
        "records": recs,
        "observed_at": datetime.now(UTC).isoformat(),
        "request_spans": len(spans),
        "visible_request_spans": len(trace_visible),
    }


async def acquire():
    p = plan()
    cases = []
    start = time.perf_counter()
    for name, changes, omitted_trace, omitted_probe, truth in p["cases"]:
        row = await capture_case(name, changes, omitted_trace, omitted_probe, p)
        row["truth"] = truth
        cases.append(row)
    return {
        "plan_sha256": PLAN_SHA,
        "cases": cases,
        "cases_sha256": digest(cases),
        "capture_wall_ms": 1000 * (time.perf_counter() - start),
    }


def normalized(records, at):
    from backend.investigator.evidence_model import build_evidence_record

    return [
        build_evidence_record(
            source_kind=r["kind"],
            target_service=r["target"],
            source_id=f"{r['kind']}:{r['target']}:{n}",
            evidence_id=f"ev-{n}",
            observed_at=at,
            ingested_at=at,
            payload=r["payload"],
            availability=r["availability"],
        )
        for n, r in enumerate(records)
    ]


def comparator(records):
    # Physical presence is not equivalent to proven completeness. Compare
    # observed detector sites separately from any complete-verdict count.
    missing = any(r["availability"] != "OBSERVED" for r in records)
    sites = set()
    for row in records:
        p = row["payload"]
        if row["kind"] == "timeseries_metrics":
            if any(
                f["actual"] != f["expected"]
                for f in p.get("functional_observations", [])
            ):
                sites.add(row["target"])
            if any(
                e["outcome"] == "EXCEPTION"
                and all(
                    g["attempts"][-1]["outcome"] == "RETURNED"
                    for g in e["dependency_attempts"]
                )
                for e in p.get("execution_observations", [])
            ):
                sites.add(row["target"])
            if p["median_local_elapsed_ns"] > p["local_limit_ns"]:
                sites.add(row["target"])
        elif row["kind"] == "distributed_traces":
            spans = p["spans"]
            by_id = {s["span_id"]: s for s in spans}
            complete = all(
                (s["parent_span_id"] is None or s["parent_span_id"] in by_id)
                and all(x in by_id for x in s["child_span_ids"])
                for s in spans
            )
            missing = missing or not complete
            for s in spans:
                if s["outcome"] == "local_exception" or s["contract_violations"] > 0:
                    sites.add(s["service"])
                if complete:
                    children = [by_id[x] for x in s["child_span_ids"]]
                    own = _exclusive(
                        s["started_ns"],
                        s["ended_ns"],
                        [(c["started_ns"], c["ended_ns"]) for c in children],
                    )
                    if own > s["budget_ms"] * 1e6:
                        sites.add(s["service"])
    return sorted(sites), "RECOMMEND_RECOVERY" if sites else (
        "ABSTAIN" if missing else "NO_FAULT_CONFIRMED"
    )


def collector_input(records, at):
    """Keep compact projection; add genuine occurrence-level collector records."""
    from backend.probes.read_only_collectors import collect_request_trace_evidence

    projected = [
        {**r, "payload": {k: v for k, v in r["payload"].items() if k != "spans"}}
        if r["kind"] == "distributed_traces"
        else r
        for r in records
    ]
    normal = normalized(projected, at)
    normal.extend(
        collect_request_trace_evidence(
            r["target"],
            r["payload"]["spans"],
            source_id=f"local-request-capture:{i}",
            observed_at=at,
            ingested_at=at,
        )
        for i, r in enumerate(records)
        if r["kind"] == "distributed_traces"
    )
    return normal


def evaluate(frozen, *, rich=False):
    from backend.investigator.causal_engine import analyze_operational_evidence

    if (
        frozen["plan_sha256"] != PLAN_SHA
        or digest(frozen["cases"]) != frozen["cases_sha256"]
        or [(r["name"], r["truth"]) for r in frozen["cases"]]
        != [(r[0], r[-1]) for r in plan()["cases"]]
    ):
        raise ValueError("Frozen population mismatch")
    comparisons = {"comparator": [], "current": []}
    if rich:
        comparisons["request_origin"] = []
        comparisons["primary_rich"] = []
    for c in frozen["cases"]:
        ts = datetime.fromisoformat(c["observed_at"])
        recs = normalized(c["records"], ts)
        rich_recs = collector_input(c["records"], ts) if rich else None
        for name in comparisons:
            begin = time.perf_counter_ns()
            if name == "comparator":
                roots, decision = comparator(c["records"])
            elif name == "request_origin":
                report = analyze_operational_evidence(
                    rich_recs, now=ts, include_compositional_findings=True
                )
                origin = report.evidence_summary["request_origin_findings"]
                roots = origin["origin_services"]
                decision = (
                    "ABSTAIN"
                    if origin["status"] != "COMPLETE_CAPTURE"
                    else ("RECOMMEND_RECOVERY" if roots else "NO_FAULT_CONFIRMED")
                )
                finding = {
                    "origin_status": origin["status"],
                    "local_events": origin["local_events"],
                    "dependency_rejections": origin["dependency_rejections"],
                    "unresolved_requests": origin["unresolved_requests"],
                    "causal_certificate": origin["causal_certificate"],
                    "additional_findings": report.evidence_summary.get(
                        "compositional_findings", {}
                    ),
                }
            else:
                report = (
                    analyze_operational_evidence(
                        rich_recs, now=ts, include_compositional_findings=True
                    )
                    if name == "primary_rich"
                    else analyze_operational_evidence(recs, now=ts)
                )
                roots, decision = (
                    sorted({r["service"] for r in report.root_causes}),
                    report.decision,
                )
            comparisons[name].append(
                {
                    "case": c["name"],
                    "truth": c["truth"],
                    "roots": roots,
                    "decision": decision,
                    **(finding if name == "request_origin" else {}),
                    "ms": (time.perf_counter_ns() - begin) / 1e6,
                }
            )
    return {
        "plan_sha256": PLAN_SHA,
        "cases_sha256": frozen["cases_sha256"],
        "results": {
            k: {
                **summarize(v),
                "site_set_equal": sum(
                    set(row["roots"]) == set(row["truth"]) for row in v
                ),
            }
            for k, v in comparisons.items()
        },
        "predictions": comparisons,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("capture", "score"))
    p.add_argument("input", type=Path)
    p.add_argument("output", type=Path, nargs="?")
    p.add_argument(
        "--rich",
        action="store_true",
        help="Also qualify the actual request-origin collector and analyzer as a scoped origin comparison.",
    )
    args = p.parse_args()
    if args.mode == "capture":
        out = asyncio.run(acquire())
        dest = args.input
    elif args.output is not None:
        out = evaluate(
            json.loads(args.input.read_text(encoding="utf-8")), rich=args.rich
        )
        dest = args.output
    else:
        p.error("score requires input and output")
    dest.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            out.get(
                "results",
                {
                    "cases": len(out.get("cases", [])),
                    "cases_sha256": out["cases_sha256"],
                },
            )
        )
    )


if __name__ == "__main__":
    main()
