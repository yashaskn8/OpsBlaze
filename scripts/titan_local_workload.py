"""Capture controlled ASGI incidents, then replay the same observations without target execution.

Qualification only; not a production detector. From the repository root:
  python -m scripts.titan_local_workload capture /tmp/asgi-input.json
  python -m scripts.titan_local_workload score /tmp/asgi-input.json /tmp/asgi-score.json
The capture includes separate oracle fields for scoring and is not a blind study.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata as metadata
import json
import sqlite3
import statistics
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx
import sqlalchemy as sa
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

CONTRACT_PATH = Path(__file__).with_name("titan_workload_contract.json")
CONTRACT_SHA = "07073b927ac6c11283c4308af3a6ffc235066a4b763e62615fa337dccaa9dbe7"


def contract():
    raw = CONTRACT_PATH.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != CONTRACT_SHA:
        raise ValueError("The frozen evaluation contract changed")
    return json.loads(raw)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def observation(kind, target, payload, availability="OBSERVED"):
    return {
        "kind": kind,
        "target": target,
        "payload": payload,
        "availability": availability,
    }


def wrap(name, handler, spans):
    async def instrument(request: Request):
        start = time.perf_counter_ns()
        value, error = None, None
        try:
            value = await handler(request)
            result = JSONResponse({"value": value})
        except (sa.exc.SQLAlchemyError, ValueError, ConnectionError) as exc:
            error = type(exc).__name__
            result = JSONResponse({"error": error}, status_code=503)
        spans.append(
            {
                "service": name,
                "code": result.status_code,
                "error": error,
                "ms": (time.perf_counter_ns() - start) / 1e6,
                "value": value,
            }
        )
        return result

    return instrument


async def capture_case(names, case, timing):
    family, db_mode, dep_mode, gap, roots = case
    db, dep, caller = names
    spans = []
    calls = 0
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            if db_mode != "schema":
                conn.exec_driver_sql("create table stock(qty integer check(qty>=0))")
                conn.exec_driver_sql(
                    "insert into stock values (?)", (0 if db_mode == "bad_data" else 7,)
                )

        async def db_handler(_):
            with engine.begin() as conn:
                if db_mode == "constraint":
                    conn.exec_driver_sql("insert into stock values (-1)")
                return conn.exec_driver_sql("select qty from stock").scalar_one()

        async def dep_handler(_):
            nonlocal calls
            calls += 1
            if dep_mode == "exception" or (dep_mode == "retry" and calls % 2 == 1):
                raise ValueError("quote not available")
            if dep_mode == "slow":
                await asyncio.sleep(timing["dependency_delay_ms"] / 1000)
            return 5

        def route(service, fn):
            return Route("/" + service, wrap(service, fn, spans))

        leaves = Starlette(routes=[route(db, db_handler), route(dep, dep_handler)])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=leaves), base_url="http://local"
        ) as inner:

            async def gateway(_):
                left, right = await asyncio.gather(
                    inner.get("/" + db), inner.get("/" + dep)
                )
                if right.status_code >= 500:
                    right = await inner.get("/" + dep)
                if left.status_code >= 500 or right.status_code >= 500:
                    raise ConnectionError("upstream response failed")
                return left.json()["value"] * right.json()["value"]

            app = Starlette(routes=[route(caller, gateway)])
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://local"
            ) as outer:
                for _ in range(timing["requests_per_case"]):
                    await outer.get("/" + caller)

        observed_schema = sa.inspect(engine).has_table("stock")
    finally:
        engine.dispose()

    slo = timing["local_slo_ms"]
    recs = []
    for i, service in enumerate(names):
        if (i == 0 and gap == "db") or (i == 1 and gap == "dep"):
            recs.append(observation("service_health", service, {}, "MISSING"))
            continue
        samples = [r for r in spans if r["service"] == service]
        last = samples[-1]["code"]
        recs.append(
            observation(
                "service_health", service, {"status_code": last, "healthy": last == 200}
            )
        )
        errors = Counter(r["error"] for r in samples if r["error"])
        recs.append(
            observation(
                "application_logs",
                service,
                {
                    "total_lines": len(samples),
                    "error_count": errors.total(),
                    "error_ratio": errors.total() / len(samples),
                    "error_categories": dict(errors),
                },
            )
        )
        ms = statistics.median(r["ms"] for r in samples)
        valid_values = [s["value"] for s in samples if s["code"] == 200]
        expected = (7, 5, 35)[i]
        recs.append(
            observation(
                "timeseries_metrics",
                service,
                {
                    "anomalous": ms >= slo,
                    "max_shift_score": ms / slo,
                    "latency_ms": ms,
                    "slo_ms": slo,
                    "contract_failures": sum(v != expected for v in valid_values),
                    "sample_count": len(samples),
                },
            )
        )
        if i == 0:
            recs.append(
                observation(
                    "runtime_diagnostics",
                    service,
                    {
                        "process_running": True,
                        "schema_present": observed_schema,
                        "database_engine": "sqlite",
                    },
                )
            )
    recs.append(
        observation(
            "service_dependencies", caller, {"edges": [[caller, db], [caller, dep]]}
        )
    )
    return {
        "case": family,
        "names": names,
        "oracle_services": [names[k] for k in roots],
        "observation_time": datetime.now(UTC).isoformat(),
        "records": recs,
        "captured_requests": len(spans),
        "request_count_by_service": dict(Counter(r["service"] for r in spans)),
    }


async def capture():
    plan = contract()
    versions = {p: metadata.version(p) for p in plan["implementations"]}
    if versions != plan["implementations"]:
        raise ValueError(f"Installed packages differ from frozen versions: {versions}")
    start = time.perf_counter()
    cases = []
    for names in plan["aliases"]:
        for case in plan["cases"]:
            cases.append(await capture_case(names, case, plan["timing_contract"]))
    impl = {}
    for pkg in ("starlette", "httpx", "sqlalchemy"):
        dist = metadata.distribution(pkg)
        paths = [
            p
            for p in dist.files or ()
            if str(p).startswith(pkg + "/") and str(p).endswith(".py")
        ]
        files = {
            str(p): hashlib.sha256(dist.locate_file(p).read_bytes()).hexdigest()
            for p in paths
        }
        impl[pkg] = {
            "version": versions.get(pkg, versions.get("SQLAlchemy")),
            "source_files": len(files),
            "source_tree_sha256": digest(files),
            "project_urls": dist.metadata.get_all("Project-URL"),
        }
    return {
        "contract": CONTRACT_SHA,
        "packages": impl,
        "sqlite": sqlite3.sqlite_version,
        "wall_ms": 1000 * (time.perf_counter() - start),
        "cases": cases,
        "cases_sha256": digest(cases),
    }


def baseline(records):
    # The last fixed topology endpoint is queried from the same input as OpsBlaze.
    gateway = next(r["target"] for r in records if r["kind"] == "service_dependencies")
    roots, missing = set(), False
    for r in records:
        if r["target"] == gateway:
            continue
        p = r["payload"]
        if r["availability"] != "OBSERVED":
            missing = True
        if (
            p.get("status_code", 0) >= 500
            or p.get("error_count", 0) > 0
            or p.get("contract_failures", 0) > 0
            or p.get("latency_ms", 0) >= p.get("slo_ms", float("inf"))
        ):
            roots.add(r["target"])
    return sorted(roots), "RECOMMEND_RECOVERY" if roots else (
        "ABSTAIN" if missing else "NO_FAULT_CONFIRMED"
    )


def diagnose(records, now, *, compositional=False):
    from backend.investigator.causal_engine import analyze_operational_evidence
    from backend.investigator.evidence_model import build_evidence_record

    normalized = [
        build_evidence_record(
            source_kind=r["kind"],
            target_service=r["target"],
            source_id=r["kind"] + ":" + r["target"],
            evidence_id=f"ev-{n}",
            payload=r["payload"],
            observed_at=now,
            ingested_at=now,
            availability=r["availability"],
        )
        for n, r in enumerate(records)
    ]
    options = {"include_compositional_findings": True} if compositional else {}
    report = analyze_operational_evidence(normalized, now=now, **options)
    findings = report.evidence_summary.get("compositional_findings", {})
    return (
        sorted({root["service"] for root in report.root_causes}),
        report.decision,
        {
            "observations": len(findings.get("local_observations", [])),
            "supported_local_effects": len(
                findings.get("supported_local_findings", [])
            ),
            "complete_explanation": findings.get("complete_explanation") is not None,
        },
    )


def summarize(rows):
    tp = fp = fn = exact = abstained = false_shams = 0
    for row in rows:
        pred, true = set(row["roots"]), set(row["truth"])
        tp += len(pred & true)
        fp += len(pred - true)
        fn += len(true - pred)
        abstained += row["decision"] == "ABSTAIN"
        false_shams += not true and bool(pred)
        exact += pred == true and row["decision"] != "ABSTAIN"
    return {
        "n": len(rows),
        "exact": exact,
        "TP": tp,
        "FP": fp,
        "FN": fn,
        "abstentions": abstained,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        "false_shams": false_shams,
        "median_analysis_ms": statistics.median(r["ms"] for r in rows),
        "max_analysis_ms": max(r["ms"] for r in rows),
    }


def score(frozen, *, compositional=False):
    plan = contract()
    if (
        frozen["contract"] != CONTRACT_SHA
        or digest(frozen["cases"]) != frozen["cases_sha256"]
        or [(r["names"], r["case"], r["oracle_services"]) for r in frozen["cases"]]
        != [
            (ns, f[0], [ns[k] for k in f[4]])
            for ns in plan["aliases"]
            for f in plan["cases"]
        ]
    ):
        raise ValueError(
            "population, acquisition or scoring truth does not match freeze"
        )
    # Imports are excluded from both steady-state analysis durations.
    from backend.investigator import causal_engine, evidence_model

    modules = [causal_engine, evidence_model]
    if compositional:
        from backend.investigator import partial_findings

        modules.append(partial_findings)
    scores = {"comparator": [], "opsblaze": []}
    for c in frozen["cases"]:
        now = datetime.fromisoformat(c["observation_time"])
        for name in scores:
            start = time.perf_counter_ns()
            if name == "comparator":
                roots, decision = baseline(c["records"])
                findings = {}
            else:
                roots, decision, findings = diagnose(
                    c["records"], now, compositional=compositional
                )
            scores[name].append(
                {
                    "case": c["case"],
                    "layout": c["names"],
                    "truth": c["oracle_services"],
                    **(
                        {"additional_findings": findings}
                        if compositional and name == "opsblaze"
                        else {}
                    ),
                    "roots": roots,
                    "decision": decision,
                    "ms": (time.perf_counter_ns() - start) / 1e6,
                }
            )
    return {
        "contract": CONTRACT_SHA,
        "capture": frozen["cases_sha256"],
        "compositional_option_requested": compositional,
        "analyzer_sha256": {
            m.__name__: hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
            for m in modules
        },
        "summary": {k: summarize(v) for k, v in scores.items()},
        "predictions": scores,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("capture").add_argument("output", type=Path)
    cmd = sub.add_parser("score")
    cmd.add_argument("input", type=Path)
    cmd.add_argument("output", type=Path)
    cmd.add_argument(
        "--compositional",
        action="store_true",
        help="Request the actual opt-in analyzer; partial findings never count as complete root referrals.",
    )
    args = parser.parse_args()
    result = (
        asyncio.run(capture())
        if args.op == "capture"
        else score(json.loads(args.input.read_text()), compositional=args.compositional)
    )
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            result.get(
                "summary",
                {
                    "cases": len(result.get("cases", [])),
                    "digest": result.get("cases_sha256"),
                },
            )
        )
    )


if __name__ == "__main__":
    main()
