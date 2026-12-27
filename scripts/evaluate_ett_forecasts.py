"""Prospectively split hourly ETT replay; predictions are separate from later truth scoring.

The candidate receives only a 120-slot historical window at each weekly origin.
Use --truth only in the independent scorer after prediction files are frozen.
The expected filenames are ETTh1.csv for development and ETTh2.csv for held.
Published source revision: 1d16c8f4f943005d613b5bc962e9eeb06058cf07.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import importlib.util
import json
from pathlib import Path
import sys

CHANNELS = ("HUFL", "HULL", "MUFL", "MULL", "LUFL", "LULL", "OT")
HORIZONS = (1, 3, 6)
HOUR = timedelta(hours=1)


def emit(model_file: Path, data: Path, split: str, truth: bool):
    spec = importlib.util.spec_from_file_location("forecast_replay_model", model_file)
    if spec is None or spec.loader is None:
        raise ValueError("missing model file")
    model = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = model
    spec.loader.exec_module(model)
    expected = {"dev": "ETTh1.csv", "held": "ETTh2.csv"}[split]
    if data.name != expected:
        raise ValueError(f"{split} must use {expected}")
    with data.open(newline="", encoding="utf-8") as f:
        rows = {}
        for row in csv.DictReader(f):
            date = datetime.fromisoformat(row["date"])
            if date in rows:
                raise ValueError("duplicate hourly slot")
            rows[date] = row
    first, end = (datetime(2017, 7, 1), datetime(2018, 1, 1)) if split == "dev" else (
        datetime(2018, 1, 1), datetime(2018, 7, 1))
    origins = [first + i * 24 * HOUR for i in range((end - first).days)
               if (first + i * 24 * HOUR).weekday() == 0]
    for origin in origins:
        for channel in CHANNELS:
            history = [float(rows[origin - i * HOUR][channel]) for i in range(119, -1, -1)]
            for scenario in ("complete", "gap_stress"):
                hist = [None if scenario == "gap_stress" and i % 11 == 5 else x for i, x in enumerate(history)]
                forecasts = {} if truth else model.forecast_series(hist, horizons=HORIZONS, step_seconds=3600,
                                                                  lower_bound=None)["horizons"]
                for h in HORIZONS:
                    out = {"origin": origin.isoformat(), "channel": channel, "steps": h, "scenario": scenario}
                    if truth:
                        out["value"] = float(rows[origin + h * HOUR][channel])
                    else:
                        report = forecasts.get(f"{h * 3600}s", {})
                        out.update(estimate=report.get("estimate"), lower=report.get("lower_90"),
                                   upper=report.get("upper_90"), method=report.get("method_used"),
                                   persistence=hist[-1])
                    yield out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-file", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "held"), required=True)
    parser.add_argument("--truth", action="store_true")
    args = parser.parse_args()
    for record in emit(args.model_file, args.data, args.split, args.truth):
        print(json.dumps(record, sort_keys=True, allow_nan=False))
