"""Score the frozen nested workloads using the same exported spans for all methods."""

from __future__ import annotations

import hashlib
import json
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

from backend.evaluation.failure_origin import collect_requests, rank_origins
from scripts.omega3_nezha import _contrast
from scripts.omega4_score import credit, digest
from scripts.omega5_workload import GROUPS, REPEATS, SEED, capture, trial

LAB = Path(".venv/o5")
METHODS = ("error_change", "leaf_change", "failed_leaf", "conditional_depth", "origin")


def _rank(scores):
    return sorted(
        ((key[0], score) for key, score in scores.items() if score),
        key=lambda p: (p[1], p[0]),
        reverse=True,
    )


def baselines(before, after):
    # Each request contributes at most once per route, including repeated calls.
    result = {}
    calls = [
        Counter(k for r in window.values() for k in r.calls)
        for window in (before, after)
    ]
    for label, field in (("error_change", "marked"), ("leaf_change", "leaves")):
        ref, inc = [
            Counter(k for r in window.values() for k in getattr(r, field))
            for window in (before, after)
        ]
        result[label] = _rank(
            {k: _contrast(v, ref[k], calls[1][k], calls[0][k]) for k, v in inc.items()}
        )
        if field == "leaves":
            result["failed_leaf"] = _rank(inc)
    failing = [r for r in after.values() if r.chain]
    scores = {}
    for route in calls[1]:
        a = sum(route in r.chain for r in failing)
        n = sum(route in r.calls for r in failing)
        b = sum(route in r.marked for r in after.values() if not r.chain)
        m = calls[1][route] - n
        if a and m and a * m > b * n:
            depth = statistics.median(
                r.chain[route] for r in failing if route in r.chain
            )
            scores[route] = (a / n - b / m, depth)
    result["conditional_depth"] = _rank(scores)
    return result


def _summary(rows):
    return {
        "windows": len(rows),
        "excluded_requests": sum(r["excluded"] for r in rows),
        "entry_exceptions": sum(r["exceptions"] for r in rows),
        **{
            name: {
                "hits": sum(r[name] for r in rows),
                "referrals": sum(r["made"][name] for r in rows),
            }
            for name in rows[0]["made"]
        },
    }


def _interval(rows, comparison):
    rng = random.Random(4709)
    delta = [
        [r["origin"] - r[comparison] for r in rows if r["group"] == g]
        for g in GROUPS[:5]
    ]
    values = sorted(
        sum(sum(rng.choices(group, k=len(group))) for group in delta) / len(rows)
        for _ in range(5000)
    )
    return [values[125], values[4874]]


def sources(*extra):
    return {
        p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for p in map(
            Path,
            (
                "backend/telemetry.py",
                "backend/evaluation/observed_spans.py",
                "backend/evaluation/failure_origin.py",
                "scripts/omega5_score.py",
                "scripts/omega5_workload.py",
                "docs/engineering/titan_omega_v/protocol.md",
                *extra,
            ),
        )
    }


def main():
    rows, estimates, manifest, timings = [], [], [], []
    start = time.process_time()
    with capture() as collector:
        for index, group in enumerate(GROUPS):
            for i in range(REPEATS):
                windows, truth, errors = trial(
                    collector, SEED + index * REPEATS + i, group
                )
                manifest.append(digest(windows))
                then = time.perf_counter_ns()
                ref, inc = map(collect_requests, windows)
                prediction = rank_origins(ref, inc)
                timings.append((time.perf_counter_ns() - then) / 1e6)
                ranks = {**baselines(ref, inc), "origin": prediction}
                estimates.append(digest(ranks))
                rows.append(
                    {
                        "group": group,
                        "control": truth is None,
                        "exceptions": errors,
                        "excluded": 192 - len(ref) - len(inc),
                        "made": {k: int(bool(v)) for k, v in ranks.items()},
                        **{k: credit(v, truth) for k, v in ranks.items()},
                    }
                )
            print(group, _summary(rows[-REPEATS:]), flush=True)
    faults = [r for r in rows if not r["control"]]
    report = {
        "sources": sources(),
        "python": sys.version.split()[0],
        "observations": digest(manifest),
        "predictions": digest(estimates),
        "grades": digest(rows),
        "by_group": {g: _summary([r for r in rows if r["group"] == g]) for g in GROUPS},
        "faults": _summary(faults),
        "controls": _summary([r for r in rows if r["control"]]),
        "comparison_cpu_s": time.process_time() - start,
        "median_ms": statistics.median(timings),
        "p95_ms": sorted(timings)[int(len(rows) * 0.95)],
        "paired_95": {k: _interval(faults, k) for k in METHODS[:-1]},
    }
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "nested.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report["faults"], report["paired_95"])


if __name__ == "__main__":
    main()
