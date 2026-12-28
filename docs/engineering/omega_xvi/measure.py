import ast
import collections
import cProfile
import hashlib
import json
import math
import pstats
import sys
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

from backend.evaluation.direct_forecast_guard import forecast_guarded_direct
from backend.security_infra_data import (
    analyze_endpoint_domain,
    validate_telemetry_integrity,
)
from backend.security_ingest import SecurityEventV2
from backend.verified_learning import (
    FEATURES,
    AdjudicatedOutcomeSample,
    fit_deterministic_logistic,
)

out = Path(sys.argv[2])
tag = sys.argv[1]


def distribution(x):
    return {
        str(p): sorted(x)[math.ceil(p * len(x) / 100) - 1] for p in (50, 95, 99, 100)
    }


def scan():
    sizes, classes, branch, dup = [], [], [], collections.Counter()
    stats = {}
    for root in (
        "backend",
        "scripts",
        "migrations",
        "tests",
        "frontend/src",
        "frontend/tests",
    ):
        n = lines = 0
        for path in sorted(Path(root).rglob("*")):
            if path.suffix not in {".py", ".ts", ".tsx", ".mjs", ".js", ".css", ".sql"}:
                continue
            src = path.read_text(encoding="utf-8-sig")
            lines += len(src.splitlines())
            n += 1
            if path.suffix != ".py":
                continue
            for f in ast.walk(ast.parse(src)):
                if isinstance(f, ast.ClassDef):
                    classes.append(f.end_lineno - f.lineno + 1)
                if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                size = f.end_lineno - f.lineno + 1
                sizes.append(size)
                branch.append(
                    (
                        1
                        + sum(
                            isinstance(
                                t,
                                (
                                    ast.If,
                                    ast.IfExp,
                                    ast.For,
                                    ast.AsyncFor,
                                    ast.While,
                                    ast.ExceptHandler,
                                    ast.comprehension,
                                    ast.match_case,
                                ),
                            )
                            + (len(t.values) - 1 if isinstance(t, ast.BoolOp) else 0)
                            for t in ast.walk(f)
                        ),
                        str(path),
                        f.name,
                    )
                )
                if size >= 6:
                    dup[
                        hashlib.sha256(
                            "".join(ast.dump(t) for t in f.body).encode()
                        ).hexdigest()
                    ] += 1
        stats[root] = [n, lines]
    return {
        "files_lines": stats,
        "functions": len(sizes),
        "function_size": distribution(sizes),
        "classes": len(classes),
        "class_size": distribution(classes),
        "branch_proxy": distribution([b[0] for b in branch]),
        "largest": sorted(branch, reverse=True)[:8],
        "identical_body_excess_percent": 100 * (1 - len(dup) / dup.total()),
    }


data = [
    [
        None
        if i % 11 == j
        else float((i * 7 + j) % 24) + math.cos(i * 0.08) + (30 if i >= 290 else 0)
        for i in range(360)
    ]
    for j in range(6)
]
data.extend([[None] * 18, [1.0] * 360, [float(i % 8) for i in range(4096)]])
samples = [
    AdjudicatedOutcomeSample(
        str(i),
        "t",
        {k: float(i % 3) for k in FEATURES},
        i % 2,
        "human",
        True,
        False,
        "a" * 64,
    )
    for i in range(64)
]


def profile(fn, n):
    fn()
    t = []
    cpu = time.process_time()
    start = time.perf_counter()
    digest = hashlib.sha256()
    for i in range(n):
        now = time.perf_counter()
        result = fn()
        t.append((time.perf_counter() - now) * 1000)
        digest.update(json.dumps(result, sort_keys=True, allow_nan=False).encode())
    wall = time.perf_counter() - start
    cpu = time.process_time() - cpu
    tracemalloc.start()
    fn()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    pr = cProfile.Profile()
    pr.runcall(fn)
    stats = pstats.Stats(pr)
    return {
        "n": n,
        "wall": wall,
        "cpu": cpu,
        "per_second": n / wall,
        "latency_ms": distribution(t),
        "peak_bytes": peak,
        "output_sha256": digest.hexdigest(),
        "top_self_s": [
            (k[2], v[1], round(v[2], 6))
            for k, v in sorted(stats.stats.items(), key=lambda kv: -kv[1][2])[:8]
        ],
    }


now = datetime(2026, 12, 1, tzinfo=UTC)


def endpoint():
    a = SecurityEventV2(
        version=2,
        tenant="demo",
        source="edr",
        event_id="e1",
        asset="app",
        kind="endpoint",
        observed=now,
        action="file_integrity",
        outcome="failure",
        severity=9,
    )
    b = a.model_copy(update={"event_id": "e2"})
    results = []
    for rows in (
        [a],
        [a, a],
        [a, b],
        [a, b.model_copy(update={"action": "process_anomaly"})],
        [a, a.model_copy(update={"severity": 8})],
    ):
        args = {"events": rows, "tenant": "demo", "investigation_id": "inv1"}
        payload, record = validate_telemetry_integrity(
            **args, until=now, freshness_report={"checked": True}, quarantined_notes=[]
        )
        try:
            flagged = (
                "ransomware_ioa"
                in analyze_endpoint_domain(**args)[0]["signals"][0]["signals"]
            )
        except ValueError as exc:
            if "conflicting observations" not in str(exc):
                raise
            flagged = "conflict rejected"
        results.append(
            [payload["corrupted_event_count"], len(record.input_evidence_refs), flagged]
        )
    return results


result = {
    "controls": endpoint(),
    "quality": scan(),
    "forecast": profile(lambda: [forecast_guarded_direct(x) for x in data], 4),
    "learning": profile(lambda: fit_deterministic_logistic(samples), 10),
}
(out / (tag + ".json")).write_text(json.dumps(result, indent=2))
print(result["controls"], result["forecast"], result["learning"])
