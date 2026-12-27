"""Descriptive DEV grader for independently listed observable forecast truths.

W6 owns held adjudication. This code never modifies a predictor or source.
Metrics preserve all positional cases, missing labels and method abstentions.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from math import sqrt
from pathlib import Path

from scripts.qualify_omega_xv_dual_forecast_guard import identities, HORIZONS, SCENARIOS


def checked(path, digest):
    with path.open("rb") as stream:
        data = stream.read(16 * 1024**2 + 1)
    if len(data) > 16 * 1024**2 or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("unexpected input bytes")
    return [json.loads(x) for x in data.splitlines()]


def score(predictions, outcomes, split):
    keys = ("dataset", "origin", "channel", "h")
    truth = {tuple(r[k] for k in keys): r["actual"] for r in outcomes}
    expected = {k + (h,) for k in identities(split) for h in HORIZONS}
    if set(truth) != expected or len(truth) != len(outcomes):
        raise ValueError("wrong truth population")
    seen = set()
    groups = defaultdict(list)
    for row in predictions:
        key = tuple(row[k] for k in keys)
        scenario = row["scenario"]
        t = key + (scenario,)
        if key not in expected or scenario not in SCENARIOS or t in seen:
            raise ValueError("wrong prediction population")
        seen.add(t)
        groups[row["dataset"], scenario].append((row, truth[key]))
    if seen != {k + (s,) for k in expected for s in SCENARIOS}:
        raise ValueError("incomplete positional predictions")

    def average(values):
        return sum(values) / len(values) if values else None

    def measures(rows, arm):
        observed = [(r, y) for r, y in rows if y is not None]
        issued = [(r, y) for r, y in observed if r[arm]["estimate"] is not None]
        band = [(r, y) for r, y in issued if r[arm]["lower"] is not None]
        mase = [
            abs(r[arm]["estimate"] - y) / r["scale"] for r, y in issued if r["scale"]
        ]
        bands = [(r, y) for r, y in band if r["scale"]]
        hits = [r[arm]["lower"] <= y <= r[arm]["upper"] for r, y in band]
        winkler = [
            (
                r[arm]["upper"]
                - r[arm]["lower"]
                + 20 * max(0, r[arm]["lower"] - y, y - r[arm]["upper"])
            )
            / r["scale"]
            for r, y in bands
        ]
        return {
            "rows": len(rows),
            "observed_targets": len(observed),
            "point_issued": len(issued),
            "interval_issued": len(band),
            "mase_samples": len(mase),
            "MASE": average(mase),
            "normalized_RMSE": sqrt(average([x * x for x in mase])) if mase else None,
            "empirical_coverage": average(hits),
            "normalized_interval_width": average(
                [(r[arm]["upper"] - r[arm]["lower"]) / r["scale"] for r, y in bands]
            ),
            "normalized_Winkler": average(winkler),
        }

    report = {}
    for (dataset, scenario), rows in sorted(groups.items()):
        paired_points = [
            (r, y)
            for r, y in rows
            if y is not None
            and all(r[m]["estimate"] is not None for m in ("incumbent", "candidate"))
        ]
        paired_bands = [
            (r, y)
            for r, y in paired_points
            if all(r[m]["lower"] is not None for m in ("incumbent", "candidate"))
        ]
        cold_paired = [
            (r, y)
            for r, y in rows
            if y is not None
            and all(r[m]["estimate"] is not None for m in ("persistence", "candidate"))
        ]
        report.setdefault(dataset, {})[scenario] = {
            "roster": len(rows),
            "all": {
                arm: measures(rows, arm)
                for arm in ("incumbent", "candidate", "persistence")
            },
            "paired_points": {
                arm: measures(paired_points, arm) for arm in ("incumbent", "candidate")
            },
            "paired_bands": {
                arm: measures(paired_bands, arm) for arm in ("incumbent", "candidate")
            },
            "candidate_vs_persistence": {
                arm: measures(cold_paired, arm) for arm in ("persistence", "candidate")
            },
            "candidate_methods": dict(
                Counter(r["candidate"]["method"] for r, y in rows)
            ),
        }
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(__doc__)
    p.add_argument("--predictions", type=Path, required=True)
    p.add_argument("--prediction-sha256", required=True)
    p.add_argument("--truth", type=Path, required=True)
    p.add_argument("--truth-sha256", required=True)
    p.add_argument("--split", choices=("dev", "held"), required=True)
    args = p.parse_args()
    print(
        json.dumps(
            score(
                checked(args.predictions, args.prediction_sha256),
                checked(args.truth, args.truth_sha256),
                args.split,
            ),
            sort_keys=True,
            allow_nan=False,
            indent=2,
        )
    )
