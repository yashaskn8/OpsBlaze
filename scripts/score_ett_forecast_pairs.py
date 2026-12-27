"""Locked-prediction ETT hourly forecast adjudicator; no candidate code is imported."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean

CHANNELS = ("HUFL", "HULL", "MUFL", "MULL", "LUFL", "LULL", "OT")
METHODS = ("incumbent", "candidate")
SCENARIOS = ("complete", "gap_stress")


def pinned_jsonl(path, sha):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("unfrozen prediction bytes")
    records = {}
    for line in raw.splitlines():
        row = json.loads(line)
        key = (row["origin"], row["channel"], row["steps"], row["scenario"])
        if key in records:
            raise ValueError("duplicate predictions")
        records[key] = row
    return records


def valid(x):
    return type(x) in (float, int) and math.isfinite(x)


def interval_loss(y, lower, upper):
    if not all(map(valid, (y, lower, upper))) or upper < lower:
        raise ValueError("invalid interval bounds")
    return (
        (upper - lower) + 20 * max(0, lower - y, y - upper),
        lower <= y <= upper,
        upper - lower,
    )


def score(csv_file, predictions):
    first, end = datetime(2018, 1, 1), datetime(2018, 7, 1)
    origins = [
        first + timedelta(days=i)
        for i in range((end - first).days)
        if (first + timedelta(days=i)).weekday() == 0
    ]
    population = {
        (d.isoformat(), c, h, s)
        for d in origins
        for c in CHANNELS
        for h in (1, 3, 6)
        for s in SCENARIOS
    }
    if any(set(p) != population for p in predictions.values()):
        raise ValueError("prediction population differs from fixed held protocol")
    with csv_file.open(newline="", encoding="utf-8") as f:
        truth = {}
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["date"])
            if t in truth:
                raise ValueError("duplicate truth timestamp")
            truth[t] = row
    report = {}
    for s in SCENARIOS:
        detail = {}
        for h in (1, 3, 6):
            by_channel = {}
            for c in CHANNELS:
                pairs = []
                persist = []
                intervals = {m: [] for m in METHODS}
                point = {m: [] for m in METHODS}
                matched_intervals = {m: [] for m in METHODS}
                for d in origins:
                    records = {
                        m: predictions[m][d.isoformat(), c, h, s] for m in METHODS
                    }
                    y = float(truth[d + timedelta(hours=h)][c])
                    last = float(truth[d][c])
                    if any(
                        not valid(r["persistence"]) or r["persistence"] != last
                        for r in records.values()
                    ):
                        raise ValueError("persistence changed: origin alignment broken")
                    if not valid(y):
                        raise ValueError("invalid target")
                    persist.append(abs(last - y))
                    if all(valid(r["estimate"]) for r in records.values()):
                        pairs.append(
                            (
                                abs(records["incumbent"]["estimate"] - y),
                                abs(records["candidate"]["estimate"] - y),
                                abs(last - y),
                            )
                        )
                    ivs = {}
                    for m, r in records.items():
                        if r["estimate"] is not None:
                            if not valid(r["estimate"]):
                                raise ValueError("invalid forecast")
                            point[m].append(abs(r["estimate"] - y))
                        if r["lower"] is None and r["upper"] is None:
                            continue
                        ivs[m] = interval_loss(y, r["lower"], r["upper"])
                        intervals[m].append(ivs[m])
                    if len(ivs) == len(METHODS):
                        for m in METHODS:
                            matched_intervals[m].append(ivs[m])

                def av(seq):
                    return mean(seq) if seq else None

                def interval_summary(rows):
                    return {
                        "n": len(rows),
                        "winkler_90": av([r[0] for r in rows]),
                        "coverage_90": av([r[1] for r in rows]),
                        "mean_width": av([r[2] for r in rows]),
                    }

                den = sum(p[2] for p in pairs)
                by_channel[c] = {
                    "n": len(origins),
                    "n_pair": len(pairs),
                    "persistence_mae": av(persist),
                    "paired": {
                        m: {
                            "mae": av([p[j] for p in pairs]),
                            "relative_mae_vs_persistence": sum(p[j] for p in pairs)
                            / den
                            if den
                            else None,
                        }
                        for j, m in enumerate(METHODS)
                    },
                    "point": {
                        m: {"n": len(point[m]), "mae": av(point[m])} for m in METHODS
                    },
                    "interval": {m: interval_summary(intervals[m]) for m in METHODS},
                    "matched_interval": {
                        m: interval_summary(matched_intervals[m]) for m in METHODS
                    },
                }
            detail[h] = by_channel
        cohort = [r for by_channel in detail.values() for r in by_channel.values()]
        report[s] = {
            "detail": detail,
            "forecasts": sum(r["n"] for r in cohort),
            "paired": sum(r["n_pair"] for r in cohort),
            "summary": {
                m: {
                    "macro_relative_mae_vs_persistence": mean(
                        r["paired"][m]["relative_mae_vs_persistence"] for r in cohort
                    )
                    if all(
                        r["paired"][m]["relative_mae_vs_persistence"] is not None
                        for r in cohort
                    )
                    else None,
                    "interval_pairs": sum(
                        r["matched_interval"][m]["n"] for r in cohort
                    ),
                    **{
                        k: mean(r["matched_interval"][m][k] for r in cohort)
                        if all(r["matched_interval"][m][k] is not None for r in cohort)
                        else None
                        for k in ("winkler_90", "coverage_90", "mean_width")
                    },
                }
                for m in METHODS
            },
        }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path)
    for method in METHODS:
        parser.add_argument(method, type=Path)
        parser.add_argument(method + "_sha")
    args = parser.parse_args()
    pred = {
        m: pinned_jsonl(getattr(args, m), getattr(args, m + "_sha")) for m in METHODS
    }
    print(
        json.dumps(
            {
                "results": score(args.csv_file, pred),
                "prediction_sha256": {m: getattr(args, m + "_sha") for m in METHODS},
                "data_sha256": hashlib.sha256(args.csv_file.read_bytes()).hexdigest(),
            },
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
