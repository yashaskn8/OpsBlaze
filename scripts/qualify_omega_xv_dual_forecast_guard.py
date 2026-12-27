"""Bounded one-shot history-only predictor for independently sealed UCI studies.

Exact latest published baseline + persistence + experimental guarded direct
horizon regression; no output or target labels admitted to this entrypoint.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
from time import process_time

from backend.evaluation.direct_forecast_guard import forecast_guarded_direct
from backend.security_forecasting import forecast_series

ROSTER = {
    "traffic": {
        "channels": ("traffic_volume",),
        "step": 3600,
        "period": 24,
        "spacing": 2,
        "dev": (datetime(2016, 1, 1), datetime(2016, 4, 1)),
        "held": (datetime(2018, 1, 1), datetime(2018, 4, 1)),
    },
    "appliances": {
        "channels": ("Appliances", "lights", "T1", "RH_1"),
        "step": 600,
        "period": 144,
        "spacing": 1,
        "dev": (datetime(2016, 2, 1), datetime(2016, 3, 1)),
        "held": (datetime(2016, 5, 1), datetime(2016, 5, 26)),
    },
}
HORIZONS = (1, 3, 6)
SCENARIOS = ("native", "gap_stress", "cold18")


def identities(split):
    expected = set()
    for dataset, spec in ROSTER.items():
        start, end = spec[split]
        j = 0
        while True:
            at = start + timedelta(days=j * spec["spacing"], hours=(6 * j) % 24)
            if at + timedelta(seconds=6 * spec["step"]) >= end:
                break
            expected.update(
                (dataset, at.isoformat(), channel) for channel in spec["channels"]
            )
            j += 1
    return expected


def _inputs(path, digest, split):
    if len(digest) != 64:
        raise ValueError("expected complete history digest")
    with path.open("rb") as stream:
        raw = stream.read(16 * 1024**2 + 1)
    if len(raw) > 16 * 1024**2 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("unverified or oversized history projection")
    roster = identities(split)
    data = {}
    for line in raw.splitlines():
        if len(line) > 32 * 1024:
            raise ValueError("oversized positional history")
        row = json.loads(line)
        if not isinstance(row, dict) or set(row) != {
            "dataset",
            "origin",
            "channel",
            "history",
        }:
            raise ValueError("expected history-only fields")
        key = (
            row["dataset"],
            datetime.fromisoformat(row["origin"]).isoformat(),
            row["channel"],
        )
        values = row["history"]
        if (
            key not in roster
            or key in data
            or not isinstance(values, list)
            or len(values) != 360
            or any(
                x is not None
                and (type(x) not in (int, float) or not -1e12 <= x <= 1e12)
                for x in values
            )
        ):
            raise ValueError("unverified history roster or invalid slot")
        data[key] = values
    if set(data) != roster:
        raise ValueError("incomplete sealed history population")
    return data


def _project(value, lower, upper):
    if value is None:
        return None
    if lower is not None:
        value = max(lower, value)
    if upper is not None:
        value = min(upper, value)
    return value


def _predictions(data):
    for (dataset, origin, channel), native in sorted(data.items()):
        spec = ROSTER[dataset]
        step, period = spec["step"], spec["period"]
        diffs = [
            abs(b - a)
            for a, b in zip(native, native[1:])
            if a is not None and b is not None
        ]
        scale = (sum(diffs) / len(diffs)) if diffs and sum(diffs) > 0 else None
        lower = None if channel == "T1" else 0.0
        upper = 100.0 if channel == "RH_1" else None
        for scenario in SCENARIOS:
            if scenario == "native":
                values = native
            elif scenario == "gap_stress":
                values = [
                    None if i % 11 == 5 or i >= 358 else v for i, v in enumerate(native)
                ]
            else:
                values = native[-18:]
            last = next((v for v in reversed(values) if v is not None), None)
            p = _project(last, lower, upper)
            elapsed = process_time()
            baseline = forecast_series(
                values,
                step_seconds=step,
                horizons=HORIZONS,
                seasonal_period=period,
                lower_bound=lower,
                upper_bound=upper,
            )["horizons"]
            incumbent_time = process_time() - elapsed
            elapsed = process_time()
            candidate = forecast_guarded_direct(
                values, horizons=HORIZONS, period=period, lower=lower, upper=upper
            )
            challenger_time = process_time() - elapsed
            for h in HORIZONS:
                report = baseline.get(f"{step * h}s", {})
                yield {
                    "dataset": dataset,
                    "origin": origin,
                    "channel": channel,
                    "h": h,
                    "scenario": scenario,
                    "scale": scale,
                    "n_observed": sum(v is not None for v in values),
                    "persistence": {"estimate": p, "lower": None, "upper": None},
                    "incumbent": {
                        "estimate": report.get("estimate"),
                        "lower": report.get("lower_90"),
                        "upper": report.get("upper_90"),
                        "method": report.get("method_used"),
                    },
                    "candidate": candidate[h],
                    "incumbent_cpu_seconds": incumbent_time,
                    "candidate_cpu_seconds": challenger_time,
                }


def run(source, digest, split, output):
    data = _inputs(source, digest, split)
    fd, tmp = tempfile.mkstemp(prefix=".xv-forecast-", dir=output.parent)
    count = 0
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for row in _predictions(data):
                stream.write(json.dumps(row, allow_nan=False, sort_keys=True) + "\n")
                count += 1
        if count != 9 * len(data):
            raise ValueError("incomplete prediction roster")
        os.link(tmp, output)
    finally:
        os.unlink(tmp)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--split", choices=("dev", "held"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(
        "sealed ordinal rows:",
        run(args.history, args.sha256, args.split, args.output),
        flush=True,
    )
