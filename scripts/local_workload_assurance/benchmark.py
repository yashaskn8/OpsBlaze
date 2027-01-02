"""Owner-controlled loopback benchmark of installed pandas/SciPy APIs.

Uses actual OpsBlaze frozen source collector and non-authorizing triage.
The local fixture's API is a Prometheus-compatible measured-response shim, not
a native Prometheus process or real production monitoring environment.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import importlib.metadata as meta
import json
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pandas as pd
from bench_env import SOURCE, output_dir
from scipy.linalg import solve

OUT = output_dir()
from backend.alert_triage import aggregate, metric_context, reference_decision
from backend.monitoring_projection import project, snapshot_digest
from backend.operational_review import collect_evidence, validate_config

N = 20
LATENCY_LIMIT = 100.0
ERROR_LIMIT = 0.10
INJECT_DELAY = 0.18
SERVICES = ("gateway", "pandas-groupby", "scipy-solver")
# Frozen phase names, benign injections and independent oracle populations.
PHASES = [
    {"id": "clean", "roots": {}, "omit": []},
    {"id": "scipy-delay", "roots": {"scipy-solver": "delay"}, "omit": []},
    {"id": "pandas-error", "roots": {"pandas-groupby": "error"}, "omit": []},
    {
        "id": "combined",
        "roots": {"pandas-groupby": "error", "scipy-solver": "delay"},
        "omit": [],
    },
    {"id": "gateway-delay", "roots": {"gateway": "delay"}, "omit": []},
    {
        "id": "gateway-and-scipy",
        "roots": {"gateway": "delay", "scipy-solver": "delay"},
        "omit": [],
    },
    {"id": "clean-missing-observation", "roots": {}, "omit": ["pandas-groupby"]},
    {
        "id": "unobserved-scipy-delay",
        "roots": {"scipy-solver": "delay"},
        "omit": ["scipy-solver"],
    },
    {"id": "recovery-control", "roots": {}, "omit": []},
]
state = {"phase": PHASES[0], "metrics": {}}
BASE = ""


def pctl(values, q):
    """Pure Python linear interpolation, independent from NumPy/SciPy."""
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def pandas_input(i):
    rows = [(j % 7, ((j * 13 + i * 11) % 101) - 50) for j in range(512)]
    expected = defaultdict(int)
    for group, val in rows:
        expected[group] += val
    return rows, dict(expected)


def scipy_input(i):
    n = 24
    matrix = [
        [4 if r == c else 1 if abs(r - c) == 1 else 0 for c in range(n)]
        for r in range(n)
    ]
    expected = [((i + r * 7) % 19) - 9 for r in range(n)]
    rhs = [sum(a * x for a, x in zip(row, expected)) for row in matrix]
    return matrix, rhs, expected


def real_call(service, i):
    """Actual direct HTTP client measured to complete response, no proxies."""
    t = time.perf_counter_ns()
    host = urlsplit(BASE)
    conn = http.client.HTTPConnection(host.hostname, host.port, timeout=4)
    try:
        conn.request("GET", f"/work/{service}?i={i}")
        res = conn.getresponse()
        body = json.loads(res.read())
        elapsed = (time.perf_counter_ns() - t) / 1e6
        return {
            "service": service,
            "status": res.status,
            "elapsed_ms": elapsed,
            "body": body,
        }
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/v1/alerts":
            return self.send_json({"status": "success", "data": {"alerts": []}})
        if u.path == "/api/v1/query":
            value = state["metrics"].get(q["query"][0])
            stamp = float(q["time"][0])
            return self.send_json(
                {
                    "status": "success",
                    "data": {
                        "resultType": "vector",
                        "result": []
                        if value is None
                        else [{"value": [stamp, str(value)]}],
                    },
                }
            )
        if not u.path.startswith("/work/"):
            self.send_error(404)
            return
        service = u.path.removeprefix("/work/")
        i = int(q["i"][0])
        phase = state["phase"]
        fault = phase["roots"].get(service)
        # Both library computations still execute when HTTP errors are injected.
        if fault == "delay":
            time.sleep(INJECT_DELAY)
        if service == "pandas-groupby":
            rows, _ = pandas_input(i)
            result = (
                pd.DataFrame(rows, columns=["group", "value"])
                .groupby("group")["value"]
                .sum()
            )
            obj = {"sums": {str(k): int(v) for k, v in result.items()}}
        elif service == "scipy-solver":
            matrix, rhs, _ = scipy_input(i)
            result = solve(
                np.array(matrix, dtype=np.float64),
                np.array(rhs, dtype=np.float64),
                assume_a="pos",
            )
            obj = {"solution": result.tolist()}
        elif service == "gateway":
            # Both calls run every phase; no short-circuit workload drift.
            children = [real_call(child, i) for child in SERVICES[1:]]
            obj = {"children": children}
            return self.send_json(
                obj, 502 if any(c["status"] >= 500 for c in children) else 200
            )
        else:
            self.send_error(404)
            return
        self.send_json(obj, 503 if fault == "error" and i % 4 == 0 else 200)


def independent_verify(phase, i, record):
    children = record["body"]["children"]
    assert [c["service"] for c in children] == list(SERVICES[1:])
    _, expected = pandas_input(i)
    assert children[0]["body"]["sums"] == {str(k): v for k, v in expected.items()}
    _, _, expected = scipy_input(i)
    result = children[1]["body"]["solution"]
    assert len(result) == len(expected) and all(
        abs(x - y) < 1e-10 for x, y in zip(result, expected)
    )
    expected_pandas = (
        503 if phase["roots"].get("pandas-groupby") == "error" and i % 4 == 0 else 200
    )
    assert children[0]["status"] == expected_pandas and children[1]["status"] == 200
    assert record["status"] == (502 if expected_pandas == 503 else 200)
    return children


def service_metrics(records, started, ended):
    times = [r["elapsed_ms"] for r in records]
    return {
        "p50_ms": pctl(times, 0.5),
        "p95_ms": pctl(times, 0.95),
        "p99_ms": pctl(times, 0.99),
        "phase_error_fraction": sum(r["status"] >= 500 for r in records) / len(records),
        "requests_per_second": len(records) / (ended - started),
    }


async def run():
    global BASE
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        BASE = f"http://127.0.0.1:{server.server_port}"
        config = validate_config(
            {
                "source_id": "owner-controlled-library-bench",
                "base_url": BASE,
                "services": {
                    service: {
                        "latency": {
                            "query": f"{service}:p95_ms",
                            "threshold": LATENCY_LIMIT,
                            "direction": "above",
                        },
                        "errors": {
                            "query": f"{service}:phase_error_fraction",
                            "threshold": ERROR_LIMIT,
                            "direction": "above",
                        },
                    }
                    for service in SERVICES
                },
                "dashboard": {
                    service: {
                        "region": "Other",
                        "queries": {
                            k: f"{service}:{k}"
                            for k in [
                                "p50_ms",
                                "p95_ms",
                                "p99_ms",
                                "requests_per_second",
                            ]
                        },
                    }
                    for service in SERVICES
                },
            }
        )
        rows = []
        try:
            for phase in PHASES:
                state["phase"] = phase
                records = {service: [] for service in SERVICES}
                begin = time.perf_counter()
                for i in range(N):
                    rec = real_call("gateway", i)
                    children = independent_verify(phase, i, rec)
                    records["gateway"].append(rec)
                    for child in children:
                        records[child["service"]].append(child)
                end = time.perf_counter()
                observed_metrics = {
                    service: service_metrics(rs, begin, end)
                    for service, rs in records.items()
                }
                state["metrics"] = {
                    f"{service}:{field}": value
                    for service, metrics in observed_metrics.items()
                    if service not in phase["omit"]
                    for field, value in metrics.items()
                }
                obs = await collect_evidence(config, allow_loopback_http=True)
                decision = reference_decision(aggregate(obs), metric_context(obs))
                digest = snapshot_digest(obs)
                actual_states = {
                    s: {name: item["state"] for name, item in group["signals"].items()}
                    for s, group in obs["service_evidence"]["services"].items()
                }
                expected_states = {
                    s: {
                        "latency": "NO_DATA"
                        if s in phase["omit"]
                        else "BREACHED"
                        if values["p95_ms"] > LATENCY_LIMIT
                        else "WITHIN_THRESHOLD",
                        "errors": "NO_DATA"
                        if s in phase["omit"]
                        else "BREACHED"
                        if values["phase_error_fraction"] > ERROR_LIMIT
                        else "WITHIN_THRESHOLD",
                    }
                    for s, values in observed_metrics.items()
                }
                assert actual_states == expected_states
                breached = {
                    s
                    for s, items in expected_states.items()
                    if "BREACHED" in items.values()
                }
                expected_decision = (
                    "REVIEW_METRICS"
                    if breached
                    else "INSUFFICIENT_TELEMETRY"
                    if phase["omit"]
                    else "NO_ACTIVE_ALERTS"
                )
                assert decision == expected_decision
                complete = not phase["omit"]
                _, summary = project(
                    obs,
                    {
                        "scope": "READ_ONLY_MONITORING_CYCLE",
                        "source_id": config["source_id"],
                        "snapshot_sha256": digest,
                        "telemetry_complete": complete,
                        "promotion_eligible": False,
                        "triage": {
                            "scope": "LOCAL_RULE_TRIAGE",
                            "status": "COMPLETED",
                            "decision": decision,
                            "snapshot_sha256": digest,
                        },
                    },
                )
                for service, item in zip(sorted(SERVICES), summary.dashboard):
                    data = observed_metrics[service]
                    for field in ("p50_ms", "p95_ms", "p99_ms", "requests_per_second"):
                        projected = getattr(item, field)
                        assert (
                            projected is None
                            if service in phase["omit"]
                            else projected == data[field]
                        )
                # Research-only comparison: threshold symptoms as if roots is NOT
                # the production rule's claim. Trace-based evidence adds per-call
                # exclusive latency and status provenance only for this serial tree.
                roots = set(phase["roots"])
                affected = set(roots) | (
                    {"gateway"} if roots & set(SERVICES[1:]) else set()
                )
                observed_affected = affected - set(phase["omit"])
                exclusive = [
                    max(
                        0,
                        r["elapsed_ms"]
                        - sum(c["elapsed_ms"] for c in r["body"]["children"]),
                    )
                    for r in records["gateway"]
                ]
                trace_roots = set()
                for child in SERVICES[1:]:
                    # Direct per-call trace is an additional observed channel,
                    # not available to the current summary collector.
                    if (
                        observed_metrics[child]["p95_ms"] > LATENCY_LIMIT
                        or observed_metrics[child]["phase_error_fraction"] > ERROR_LIMIT
                    ):
                        trace_roots.add(child)
                if pctl(exclusive, 0.95) > LATENCY_LIMIT:
                    trace_roots.add("gateway")
                row = {
                    "phase": phase,
                    "requests": N,
                    "validated_library_results": N * 2,
                    "metrics": observed_metrics,
                    "decision": decision,
                    "expected_decision": expected_decision,
                    "summary": summary.model_dump(),
                    "source_snapshot_sha256": digest,
                    "source_snapshot": obs,
                    "actual_states": actual_states,
                    "affected_expected": sorted(observed_affected),
                    "breached_symptoms": sorted(breached),
                    "injected_roots": sorted(roots),
                    "naive_symptom_as_root_exact": breached == roots,
                    "matched_affected_set": breached == observed_affected,
                    "extra_serial_trace_candidate_roots": sorted(trace_roots),
                    "extra_serial_trace_exact": trace_roots == roots,
                    "exclusive_p95_ms": pctl(exclusive, 0.95),
                    "request_records": records["gateway"],
                }
                rows.append(row)
                (OUT / "results.json").write_text(
                    json.dumps(rows, indent=2, allow_nan=False)
                )
                print(
                    json.dumps(
                        {
                            k: row[k]
                            for k in [
                                "decision",
                                "injected_roots",
                                "metrics",
                                "breached_symptoms",
                                "extra_serial_trace_candidate_roots",
                                "exclusive_p95_ms",
                            ]
                        }
                    ),
                    flush=True,
                )
        finally:
            server.shutdown()
    summary = {
        "phases": len(rows),
        "requests": N * len(rows),
        "library_results_validated": N * len(rows) * 2,
        "collector_threshold_states_matched": len(rows) * len(SERVICES) * 2,
        "triage_decisions_matched": sum(
            r["decision"] == r["expected_decision"] for r in rows
        ),
        "dashboard_projections_matched": len(rows) * len(SERVICES) * 4,
        "affected_set_exact": sum(r["matched_affected_set"] for r in rows),
        "naive_symptom_as_root_exact": sum(
            r["naive_symptom_as_root_exact"] for r in rows
        ),
        "extra_serial_trace_exact": sum(r["extra_serial_trace_exact"] for r in rows),
        "native_ingestion_claim": False,
        "production_root_cause_claim": False,
        "source_identity": SOURCE,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    manifest = {
        "phases": PHASES,
        "n_per_phase": N,
        "latency_threshold_ms": LATENCY_LIMIT,
        "error_fraction_threshold": ERROR_LIMIT,
        "injected_delay_seconds": INJECT_DELAY,
        "source_identity": SOURCE,
        "packages": {name: meta.version(name) for name in ("pandas", "scipy", "numpy")},
        "benchmark_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "scope": "owner-controlled loopback, real installed library API calculations; Prometheus-compatible measured-response shim; fixed diagnostic branches, no blind or real production accuracy claim",
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2))
    asyncio.run(run())
