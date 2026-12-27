"""Descriptive MASE using adjacent observed first differences in each prior 120-slot history."""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from scripts.score_ett_forecast_pairs import CHANNELS, METHODS, SCENARIOS, pinned_jsonl


def history_scale(values):
    differences = [
        abs(b - a)
        for a, b in itertools.pairwise(values)
        if a is not None and b is not None
    ]
    if not differences:
        return None
    val = float(np.mean(differences))
    return val if val > 0 else None


def run(truth_file, receipt, predictions):
    if hashlib.sha256(truth_file.read_bytes()).hexdigest() != receipt["data_sha256"]:
        raise ValueError("unfrozen source")
    with truth_file.open(newline="") as f:
        rows = {datetime.fromisoformat(r["date"]): r for r in csv.DictReader(f)}
    draws = np.random.default_rng(20261227).integers(0, 26, (4000, 26))
    out = {}
    for s in SCENARIOS:
        vals = np.full((26, len(CHANNELS), 3, 2), np.nan)
        undefined = 0
        for i in range(26):
            d = datetime(2018, 1, 1) + timedelta(days=7 * i)
            for j, c in enumerate(CHANNELS):
                hist = [
                    float(rows[d - timedelta(hours=119 - k)][c])
                    if not (s == "gap_stress" and k % 11 == 5)
                    else None
                    for k in range(120)
                ]
                scale = history_scale(hist)
                if scale is None:
                    undefined += 1
                    continue
                for z, h in enumerate((1, 3, 6)):
                    y = float(rows[d + timedelta(hours=h)][c])
                    for l, m in enumerate(METHODS):
                        est = predictions[m][d.isoformat(), c, h, s]["estimate"]
                        if est is None:
                            raise ValueError("unexpected abstention")
                        vals[i, j, z, l] = abs(est - y) / scale
        ctr = np.nanmean(vals, axis=(0, 1, 2))
        delta = vals[..., 1] - vals[..., 0]
        dist = np.nanmean(delta[draws], axis=(1, 2, 3))
        out[s] = {
            "undefined_origin_channels": undefined,
            "possible_origin_channels": 26 * len(CHANNELS),
            "paired_forecasts": int(np.isfinite(vals[..., 0]).sum()),
            "incumbent_mase": float(ctr[0]),
            "candidate_mase": float(ctr[1]),
            "delta": float(ctr[1] - ctr[0]),
            "paired_week_resampled_delta_95": np.quantile(
                dist, [0.025, 0.975]
            ).tolist(),
        }
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("truth", type=Path)
    p.add_argument("receipt", type=Path)
    for m in METHODS:
        p.add_argument(m, type=Path)
    a = p.parse_args()
    rec = json.loads(a.receipt.read_text())
    pred = {
        m: pinned_jsonl(getattr(a, m), rec["prediction_sha256"][m]) for m in METHODS
    }
    print(
        json.dumps(
            {
                "scope": "Supplemental descriptive MASE, selected after frozen primary study; no model or case selection. Scale=mean absolute adjacent observed difference in trailing 120 actual slots. Zero/nonexistent scales are explicitly counted, never replaced by an epsilon. Four thousand paired weekly resamples, seed 20261227.",
                "result": run(a.truth, rec, pred),
                "promotion_eligible": False,
            },
            sort_keys=True,
            indent=2,
        )
    )
