"""Frozen comparisons for an offline execution-path diagnostic. Run from the project root."""

from __future__ import annotations

import hashlib
import json
import random
import statistics
import time
from collections import defaultdict
from pathlib import Path

from backend.investigator.execution_path import path_window, rank_path_loss
from scripts.omega3_nezha import _contrast
from scripts.omega4_workload import STRATA, execute

LAB = Path(".venv/o4")
SEED = 26585566302982605
REPLICATES = 64


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def sources():
    return {
        p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for p in [
            Path("backend/investigator/execution_path.py"),
            *sorted(Path("scripts").glob("omega4*.py")),
            Path("scripts/omega3_nezha.py"),
            Path("docs/engineering/titan_omega_iv/protocol.md"),
        ]
    }


def _simple(before, after, mode):
    def pool(window):
        calls, hits = defaultdict(set), defaultdict(set)
        for route, traces in window.calls.items():
            calls[route if mode == "operation" else route[:1]].update(traces)
        for (route, site), traces in window.hits.items():
            hits[route if mode == "operation" else route[:1], site].update(traces)
        return calls, hits

    (ref, old), (inc, new) = pool(before), pool(after)
    scores = defaultdict(float)
    for key, site in new if mode == "error" else old:
        if mode == "error" and site != "error":
            continue
        a, b = len(old[key, site]), len(new[key, site])
        n, m = len(ref[key]), len(inc[key])
        score = _contrast(b, a, m, n) if mode == "error" else _contrast(a, b, n, m)
        if score > 0:
            scores[key[0]] = max(scores[key[0]], score)
    return sorted(scores.items(), key=lambda x: (-x[1], x[0]))


def predict(before, after):
    return {
        **{
            mode: _simple(before, after, mode)
            for mode in ("error", "service", "operation")
        },
        "path": rank_path_loss(before, after),
    }


def credit(prediction, truth):
    if not prediction or truth is None:
        return 0.0
    top = [s for s, v in prediction if v == prediction[0][1]]
    return float(truth in top) / len(top)


def interval(rows, baseline):
    # Resample whole interventions, paired across methods within each fault stratum.
    rng = random.Random(8428)
    groups = [
        [r["path"] - r[baseline] for r in rows if r["group"] == g] for g in STRATA[:4]
    ]
    samples = sorted(
        sum(sum(rng.choices(g, k=len(g))) for g in groups) / len(rows)
        for _ in range(5000)
    )
    return [samples[125], samples[4874]]


def main():
    report = {"sources": sources(), "seed": SEED}
    observations, estimates, rows, timings = [], [], [], []
    for group_id, group in enumerate(STRATA):
        for i in range(REPLICATES):
            raw, live, truth, errors = execute(SEED + group_id * REPLICATES + i, group)
            observations.append(digest([raw, live]))
            start = time.perf_counter_ns()
            ref, inc = path_window(*raw), path_window(*live)
            joined = time.perf_counter_ns()
            predictions = predict(ref, inc)
            t = time.perf_counter_ns()
            assert rank_path_loss(ref, inc) == predictions["path"]
            timings.append((joined - start + time.perf_counter_ns() - t) / 1e6)
            estimates.append(digest(predictions))
            rows.append(
                {
                    "group": group,
                    "errors": errors,
                    "control": truth is None,
                    "referred": {k: int(bool(v)) for k, v in predictions.items()},
                    **{k: credit(v, truth) for k, v in predictions.items()},
                }
            )

    def summary(batch):
        return {
            "n": len(batch),
            "exceptions": sum(r["errors"] for r in batch),
            **{
                k: {
                    "hits": sum(r[k] for r in batch),
                    "referred": sum(r["referred"][k] for r in batch),
                }
                for k in rows[0]["referred"]
            },
        }

    faults = [r for r in rows if not r["control"]]
    report.update(
        {
            "by_group": {
                g: summary([r for r in rows if r["group"] == g]) for g in STRATA
            },
            "faults": summary(faults),
            "paired_95": {
                k: interval(faults, k) for k in ("error", "service", "operation")
            },
            "median_ms": statistics.median(timings),
            "p95_ms": sorted(timings)[int(len(timings) * 0.95)],
            "observations": digest(observations),
            "predictions": digest(estimates),
            "grades": digest(rows),
        }
    )
    LAB.mkdir(exist_ok=True, parents=True)
    (LAB / "fresh.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report["faults"], report["paired_95"])


if __name__ == "__main__":
    main()
