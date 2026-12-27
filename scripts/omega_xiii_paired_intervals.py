"""Paired uncertainty on complete historical evaluation assets, not individual points."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

METRICS = ("mean_ap", "event_recall", "false_alert_starts_per_asset")


def paired_intervals(baseline: list[dict], candidate: list[dict]) -> dict:
    left = {row["id"]: row for row in baseline}
    right = {row["id"]: row for row in candidate}
    if (
        not 2 <= len(left) <= 100
        or left.keys() != right.keys()
        or len(left) != len(baseline)
        or len(right) != len(candidate)
    ):
        raise ValueError("aligned, distinct asset populations required")

    def arrays(rows):
        return np.array(
            [
                [
                    (np.nan if rows[k]["ap"] is None else rows[k]["ap"]),
                    rows[k]["hits"],
                    rows[k]["windows"],
                    rows[k]["false_alert_starts"],
                ]
                for k in sorted(rows)
            ],
            dtype=float,
        )

    one, two = arrays(left), arrays(right)
    if not np.array_equal(one[:, 2], two[:, 2]) or not np.array_equal(
        np.isnan(one[:, 0]), np.isnan(two[:, 0])
    ):
        raise ValueError("paired event denominators and AP support must be identical")
    if np.any(np.sum(one[:, 2]) == 0) or np.isnan(one[:, 0]).all():
        raise ValueError("event/AP contrast undefined on population without positives")

    def summary(a):
        finite = ~np.isnan(a[:, :, 0])
        aps = np.divide(
            np.nansum(a[:, :, 0], axis=1),
            finite.sum(axis=1),
            out=np.full(a.shape[0], np.nan),
            where=finite.any(axis=1),
        )
        wins = np.sum(a[:, :, 2], axis=1)
        recall = np.divide(
            a[:, :, 1].sum(axis=1),
            wins,
            out=np.full(a.shape[0], np.nan),
            where=wins > 0,
        )
        return np.column_stack((aps, recall, np.mean(a[:, :, 3], axis=1)))

    rng = np.random.default_rng(730013)
    indices = rng.integers(len(one), size=(10000, len(one)))
    resampled = summary(two[indices]) - summary(one[indices])
    observed = summary(two[None, :, :]) - summary(one[None, :, :])
    return {
        key: {
            "delta": float(observed[0, i]),
            "percentile_95": np.nanquantile(resampled[:, i], [0.025, 0.975]).tolist(),
            "valid_resamples": int(np.isfinite(resampled[:, i]).sum()),
        }
        for i, key in enumerate(METRICS)
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("reports", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    data = {}
    for label in ("NAB_RECOVERY", "NAB_TRANSFER", "NAB_RANK_TRANSFER"):
        data[label] = json.loads(
            (args.reports / f"TITAN_OMEGA_XIII_{label}.json").read_text()
        )
    for label in ("NAB_REGIME_REPLAY", "NAB_INCIDENT_POLICY"):
        item = json.loads((args.reports / f"TITAN_OMEGA_XIII_{label}.json").read_text())
        data.update(
            {f"{label}:{name}": profile for name, profile in item["profiles"].items()}
        )
    baseline = data["NAB_RECOVERY"]["baseline"]["per_stream"]
    result = {
        "scope": "EXPOSED descriptive paired bootstrap, 24 historical series as clusters, 10000 draws, seed 730013. Within-series dependence retained. Correlation across related series, post-hoc design and selection uncertainty are not accounted for. No population generalization or qualification.",
        "no_positive_series": "per-series AP undefined and omitted; no-positive-only resamples undefined for AP or event recall, never reclassified as zero.",
        "units": "Changes are candidate minus incumbent; false starts per asset are counts, not rates per asset-day.",
        "paired_intervals": {
            key: paired_intervals(baseline, report["candidate"]["per_stream"])
            for key, report in data.items()
        },
        "real_world_effect_authorized": False,
    }
    args.out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
