"""Independent ordinal SMD cohort scoring with paired machine-cluster sensitivity."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from scripts.score_smd_subspace_pairs import score_pairs

SPLITS = {
    "dev": tuple(f"machine-{i}-3" for i in (1, 2, 3)),
    "held": tuple(f"machine-{i}-{j}" for i in (1, 2, 3) for j in (4, 5)),
}
METHODS = ("marginal", "conditioned")


def exact_cluster_interval(result):
    machines = list(result["machines"].values())
    n = len(machines)
    # With three or six units, enumerate the finite empirical machine bootstrap exactly.
    panel = np.asarray(
        [
            [
                [
                    r[m][k]
                    for k in (
                        "tp",
                        "fp",
                        "tn",
                        "fn",
                        "average_precision",
                        "roc_auc",
                        "false_starts_outside_truth",
                    )
                ]
                for m in METHODS
            ]
            for r in machines
        ]
    )
    ids = np.indices((n,) * n, dtype=np.int8).reshape(n, -1).T
    sums = panel[ids].sum(axis=1)
    t, f, z, h, ap, roc, starts = np.moveaxis(sums, 2, 0)

    def rat(x, y):
        return np.divide(x, y, out=np.full_like(x, np.nan), where=y > 0)

    vals = {
        "f1": rat(2 * t, 2 * t + f + h),
        "precision": rat(t, t + f),
        "recall": rat(t, t + h),
        "fpr": rat(f, f + z),
        "macro_machine_ap": ap / n,
        "macro_machine_roc_auc": roc / n,
        "false_starts_per_1000_observations": rat(starts * 1000, t + f + z + h),
    }
    return {
        k: {
            "paired_delta_ci95": np.nanpercentile(
                v[:, 1] - v[:, 0], [2.5, 97.5]
            ).tolist(),
            "valid_replicates": int(np.isfinite(v[:, 1] - v[:, 0]).sum()),
            "total_replicates": len(ids),
        }
        for k, v in vals.items()
    }


def run(labels, predictions, pins, split):
    names = SPLITS[split]
    stats = score_pairs(labels, predictions, pins, machine_ids=names, methods=METHODS)
    pooled_dwell = {m: [] for m in METHODS}
    common = []
    counts = {"neither": 0, "marginal_only": 0, "conditioned_only": 0, "both": 0}
    for k in names:
        y = np.loadtxt(labels / (k + ".txt"), dtype=float).astype(bool)
        flags = np.load(predictions / (k + ".npy"), allow_pickle=False)[:, 2:].astype(
            bool
        )
        starts = flags & ~np.r_[np.zeros((1, 2), bool), flags[:-1]]
        for j, name in enumerate(METHODS):
            initial = np.flatnonzero(starts[:, j])
            final = np.flatnonzero(flags[:, j] & ~np.r_[flags[1:, j], False])
            dwell = final - initial + 1
            reported = stats["machines"][k][name]
            assert len(initial) == reported["false_starts_outside_truth"] + reported[
                "duplicate_starts_within_episode"
            ] + len(reported["new_start_delays_samples"])
            reported["all_alert_starts"] = len(initial)
            reported["total_alert_samples"] = int(dwell.sum())
            reported["mean_alert_dwell_samples"] = (
                float(dwell.mean()) if len(dwell) else None
            )
            reported["median_alert_dwell_samples"] = (
                float(np.median(dwell)) if len(dwell) else None
            )
            reported["p95_alert_dwell_samples"] = (
                float(np.percentile(dwell, 95)) if len(dwell) else None
            )
            pooled_dwell[name].extend(dwell.tolist())
        on = np.flatnonzero(y & ~np.r_[False, y[:-1]])
        off = np.flatnonzero(y & ~np.r_[y[1:], False])
        for a, b in zip(on, off, strict=True):
            delays = [np.flatnonzero(starts[a : b + 1, m]) for m in (0, 1)]
            hit = tuple(len(x) > 0 for x in delays)
            key = {
                (False, False): "neither",
                (True, False): "marginal_only",
                (False, True): "conditioned_only",
                (True, True): "both",
            }[hit]
            counts[key] += 1
            if all(hit):
                common.append(int(delays[1][0] - delays[0][0]))
    for name, dwell in pooled_dwell.items():
        stats["summary"][name].update(
            all_alert_starts=len(dwell),
            total_alert_samples=sum(dwell),
            mean_alert_dwell_samples=float(np.mean(dwell)) if dwell else None,
            median_alert_dwell_samples=float(np.median(dwell)) if dwell else None,
            p95_alert_dwell_samples=float(np.percentile(dwell, 95)) if dwell else None,
        )
    stats.update(
        split=split,
        methods=list(METHODS),
        paired_machine_cluster=exact_cluster_interval(stats),
        new_start_paired_episode_coverage=counts,
        paired_common_event_median_delay_change_samples=float(np.median(common))
        if common
        else None,
        limits="Fixed public machine cohorts; intervals resample designated machines, not independent enterprises; conditional delay excludes events missed by either arm. No time-unit inference; all samples included, no point adjustment.",
        publisher_revision="7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4",
    )
    return stats


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("labels", type=Path)
    p.add_argument("predictions", type=Path)
    p.add_argument("split", choices=SPLITS)
    p.add_argument("--flag", action="append", required=True, help="MACHINE=sha256")
    a = p.parse_args()
    pins = dict(r.split("=", 1) for r in a.flag)
    print(
        json.dumps(
            run(a.labels, a.predictions, pins, a.split),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
