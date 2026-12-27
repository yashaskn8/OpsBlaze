"""Paired public-station forecast uncertainty and RMSE. Resample whole weekly origins."""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from scripts.score_ett_forecast_pairs import CHANNELS, METHODS, SCENARIOS, pinned_jsonl


def summarize(loss):
    """Rows: origins × channels × horizons × [AE, SE, persistence AE/SE, Winkler, width, coverage]."""
    sums = loss.sum(axis=(0, 2))
    if np.any(sums[..., 2:4] <= 0):
        raise ValueError("relative score has zero denominator")
    return np.stack(
        (
            np.mean(sums[..., 0] / sums[..., 2], axis=-1),
            np.mean(np.sqrt(sums[..., 1] / sums[..., 3]), axis=-1),
            np.mean(sums[..., 4] / sums[..., 2], axis=-1),
            np.mean(sums[..., 5] / sums[..., 2], axis=-1),
            np.mean(sums[..., 6] / (loss.shape[0] * loss.shape[2]), axis=-1),
            np.mean(np.sqrt(sums[..., 1] / (loss.shape[0] * loss.shape[2])), axis=-1),
        ),
        axis=-1,
    )


def adjudicate(truth_file, predictions):
    with truth_file.open(newline="") as f:
        truth = {datetime.fromisoformat(r["date"]): r for r in csv.DictReader(f)}
    origins = [datetime(2018, 1, 1) + timedelta(days=7 * k) for k in range(26)]
    rng = np.random.default_rng(20261227)
    draws = rng.integers(0, len(origins), size=(4000, len(origins)))
    out = {}
    for s in SCENARIOS:
        matrices = []
        for model in METHODS:
            data = np.zeros((26, len(CHANNELS), 3, 7), float)
            for i, d in enumerate(origins):
                for j, c in enumerate(CHANNELS):
                    for k, h in enumerate((1, 3, 6)):
                        p = predictions[model][d.isoformat(), c, h, s]
                        y = float(truth[d + timedelta(hours=h)][c])
                        ae = abs(y - p["estimate"])
                        lo, hi = p["lower"], p["upper"]
                        ref = abs(y - float(truth[d][c]))
                        if not lo <= p["estimate"] <= hi:
                            raise ValueError("incoherent interval/point")
                        data[i, j, k] = (
                            ae,
                            ae * ae,
                            ref,
                            ref * ref,
                            hi - lo + 20 * max(0, lo - y, y - hi),
                            hi - lo,
                            lo <= y <= hi,
                        )
            matrices.append(data)
        point = [summarize(m) for m in matrices]
        dist = np.stack(
            [summarize(matrices[1][idx]) - summarize(matrices[0][idx]) for idx in draws]
        )
        lo, hi = np.quantile(dist, [0.025, 0.975], axis=0)
        out[s] = {
            key: {
                "incumbent": point[0][k],
                "candidate": point[1][k],
                "delta": point[1][k] - point[0][k],
                "paired_week_resampled_delta_95": [lo[k], hi[k]],
            }
            for k, key in enumerate(
                (
                    "relative_mae",
                    "relative_rmse",
                    "scaled_winkler_90",
                    "scaled_width",
                    "coverage",
                    "mean_channel_rmse_native_units",
                )
            )
        }
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("truth", type=Path)
    parser.add_argument("score_receipt", type=Path)
    for m in METHODS:
        parser.add_argument(m, type=Path)
    args = parser.parse_args()
    import hashlib

    rec = json.loads(args.score_receipt.read_text())
    if hashlib.sha256(args.truth.read_bytes()).hexdigest() != rec["data_sha256"]:
        raise ValueError("truth bytes do not match frozen primary study")
    pred = {
        m: pinned_jsonl(getattr(args, m), rec["prediction_sha256"][m]) for m in METHODS
    }
    result = adjudicate(args.truth, pred)
    for s in SCENARIOS:
        for m in METHODS:
            if not np.isclose(
                result[s]["relative_mae"][m],
                rec["results"][s]["primary_channel_scaled"][m]["relative_mae"],
            ):
                raise ValueError("primary and supplementary scorer disagree")
    print(
        json.dumps(
            {
                "paired": result,
                "resampling": "4000 paired resamples, seed 20261227, of 26 nonoverlapping weekly origin windows; one station, temporal dependence possible. Exploratory CIs, not simultaneous or external guarantees.",
                "promotion_eligible": False,
            },
            indent=2,
            sort_keys=True,
        )
    )
