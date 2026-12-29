"""Replay only the three exposed SMD development machines with one BLAS thread."""

import hashlib
import json
from pathlib import Path
from time import perf_counter, process_time

import numpy as np
from threadpoolctl import threadpool_limits

from backend.timeseries_intelligence import compute_tsbad_range_vus_pr
from docs.engineering.omega_xvii.compare_smd import load
from scripts.genesis3_anomaly import predict
from scripts.predict_genesis2_fast_reference import evaluate as baseline
from scripts.score_smd_subspace_pairs import evaluate

MACHINES = ("machine-1-3", "machine-2-3", "machine-3-3")
ARMS = ("marginal", "dual_huber", "multivariate_quad", "fast_reference", "signed_root")


def run() -> dict:
    root = Path(".venv/xvii/smd")
    predictions = {}
    for machine in MACHINES:
        train, test = (load(root, machine, role, "dev") for role in ("train", "test"))
        cut = 2 * len(train) // 3
        fit, cal = train[:cut], train[cut:]
        predictions[machine] = {}
        for name in ARMS:
            cpu, wall = process_time(), perf_counter()
            if name == "signed_root":
                score, flags, high = predict(fit, cal, test)
            else:
                _, score, _, flags, high, _ = baseline(name, fit, cal, test)
            cost = {"cpu_s": process_time() - cpu, "wall_s": perf_counter() - wall}
            predictions[machine][name] = score, flags, high, cost

    results = {}
    for machine, arms in predictions.items():
        truth = load(root, machine, "test_label", "dev")
        results[machine] = {}
        for name, (score, flags, high, cost) in arms.items():
            if score.shape != truth.shape or not np.array_equal(flags, score > high):
                raise ValueError("unpaired scores or alert policy mismatch")
            stats = evaluate(truth, score, flags)
            hits = len(stats["new_start_delays_samples"])
            starts = int(np.count_nonzero(flags & ~np.r_[False, flags[:-1]]))
            results[machine][name] = dict(
                stats,
                **cost,
                threshold=high,
                starts=starts,
                hits=hits,
                strict_event_f1=2 * hits / (stats["episodes"] + starts),
                vus_pr_w20_t250=compute_tsbad_range_vus_pr(truth, score),
                scores_sha256=hashlib.sha256(score.tobytes()).hexdigest(),
                flags_sha256=hashlib.sha256(flags.tobytes()).hexdigest(),
            )
    summary = {}
    for name in ARMS:
        rows = [arms[name] for arms in results.values()]
        totals = {
            k: sum(row[k] for row in rows)
            for k in (
                "tp",
                "fp",
                "tn",
                "fn",
                "hits",
                "episodes",
                "starts",
                "false_starts_outside_truth",
                "duplicate_starts_within_episode",
                "cpu_s",
                "wall_s",
            )
        }
        delays = [v for row in rows for v in row["new_start_delays_samples"]]
        summary[name] = dict(
            **totals,
            macro={
                k: float(np.mean([row[k] for row in rows]))
                for k in (
                    "average_precision",
                    "roc_auc",
                    "vus_pr_w20_t250",
                    "f1",
                )
            },
            pooled_fpr=totals["fp"] / (totals["fp"] + totals["tn"]),
            strict_event_f1=2
            * totals["hits"]
            / (totals["episodes"] + totals["starts"]),
            median_detected_delay=float(np.median(delays)) if delays else None,
        )
    return {
        "scope": "Exposed SMD DEV used for model selection. Conditional delays cover different hits. Cost includes fit, calibration and test.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "machines": {
            machine: {
                name: {k: v for k, v in row.items() if not k.endswith("_delays_samples")}
                for name, row in arms.items()
            }
            for machine, arms in results.items()
        },
        "summary": summary,
    }


if __name__ == "__main__":
    with threadpool_limits(limits=1):
        print(json.dumps(run(), indent=2, sort_keys=True, allow_nan=False))
