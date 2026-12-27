"""Bounded predictor for W6-sealed Beijing Multi-Site Air Quality histories.

Source: UCI dataset 501, CC BY 4.0; disjoint stations and years. Historical
site/channel metrics are forecast targets, not security incidents.
Input is already-cut history only; actual future values are joined by W6.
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

from backend.evaluation.causal_forecast_mixture import forecast_mixture
from backend.security_forecasting import forecast_series

CHANNELS = (
    "PM2.5",
    "PM10",
    "SO2",
    "NO2",
    "CO",
    "O3",
    "TEMP",
    "PRES",
    "DEWP",
    "RAIN",
    "WSPM",
)
STATIONS = (
    "Aotizhongxin",
    "Changping",
    "Dingling",
    "Dongsi",
    "Guanyuan",
    "Gucheng",
    "Huairou",
    "Nongzhanguan",
    "Shunyi",
    "Tiantan",
    "Wanliu",
    "Wanshouxigong",
)
ORDER = sorted(
    STATIONS,
    key=lambda s: hashlib.sha256(("omega-xiv-w4-prsa-v1:" + s).encode()).digest(),
)
HORIZONS = (1, 3, 6)
SCENARIOS = ("native", "gap_stress", "cold18")


def identities(split):
    year = {"dev": 2015, "held": 2016}[split]
    base = datetime(year, 3, 1)
    stations = ORDER[:6] if split == "dev" else ORDER[6:]
    dates = [
        (base + timedelta(days=7 * j, hours=(6 * j) % 24)).isoformat()
        for j in range(26)
    ]
    return {
        (station, origin, channel)
        for station in stations
        for origin in dates
        for channel in CHANNELS
    }


def _records(source, split, digest):
    if len(digest) != 64:
        raise ValueError("expected complete source SHA-256")
    with source.open("rb") as f:
        data = f.read(32 * 1024**2 + 1)
    if len(data) > 32 * 1024**2 or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("unverified or oversized history projection")
    roster = identities(split)
    result = {}
    for line in data.splitlines():
        if len(line) > 16_384:
            raise ValueError("oversized history record")
        row = json.loads(line)
        if not isinstance(row, dict) or set(row) != {
            "station",
            "origin",
            "channel",
            "history",
        }:
            raise ValueError("projected records must contain history only")
        key = (
            row["station"],
            datetime.fromisoformat(row["origin"]).isoformat(),
            row["channel"],
        )
        history = row["history"]
        if (
            key not in roster
            or key in result
            or not isinstance(history, list)
            or len(history) != 120
            or any(
                x is not None
                and (type(x) not in (int, float) or not -1e12 <= x <= 1e12)
                for x in history
            )
        ):
            raise ValueError("invalid/duplicate member or history values")
        result[key] = history
    if set(result) != roster:
        raise ValueError("incomplete frozen station/channel/origin roster")
    return result


def _model_record(report, h):
    row = report.get(f"{h * 3600}s", {})
    return {
        "estimate": row.get("estimate"),
        "lower": row.get("lower_90"),
        "upper": row.get("upper_90"),
    }


def _predict(rows):
    for (station, origin, channel), native in sorted(rows.items()):
        diffs = [
            abs(b - a)
            for a, b in zip(native, native[1:])
            if a is not None and b is not None
        ]
        scale = sum(diffs) / len(diffs) if diffs and sum(diffs) > 0 else None
        lower = None if channel in ("TEMP", "DEWP") else 0.0
        # Bounds constrain forecasts, not publisher observations; an observed
        # sensor deviation remains evidence. Never silently drop a finite row.
        for scenario in SCENARIOS:
            if scenario == "native":
                series = native
            elif scenario == "gap_stress":
                series = [
                    None if i % 11 == 5 or i >= 118 else x for i, x in enumerate(native)
                ]
            else:
                series = native[-18:]
            last = next((x for x in reversed(series) if x is not None), None)
            before = process_time()
            b = forecast_series(
                series, step_seconds=3600, horizons=HORIZONS, lower_bound=lower
            )["horizons"]
            incumbent_time = process_time() - before
            before = process_time()
            c = forecast_mixture(series, horizons=HORIZONS, period=24, lower=lower)
            candidate_time = process_time() - before
            for h in HORIZONS:
                x = c[h]
                yield {
                    "station": station,
                    "origin": origin,
                    "channel": channel,
                    "h": h,
                    "scenario": scenario,
                    "scale": scale,
                    "n_observed": sum(v is not None for v in series),
                    "persistence": {"estimate": last, "lower": None, "upper": None},
                    "incumbent": _model_record(b, h),
                    "candidate": x,
                    "incumbent_cpu_seconds": incumbent_time,
                    "candidate_cpu_seconds": candidate_time,
                }


def emit(source, output, split, digest):
    data = _records(source, split, digest)
    fd, temp = tempfile.mkstemp(prefix=".forecast-pending-", dir=output.parent)
    count = 0
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            for prediction in _predict(data):
                out.write(
                    json.dumps(prediction, sort_keys=True, allow_nan=False) + "\n"
                )
                count += 1
        if count != len(data) * len(HORIZONS) * len(SCENARIOS):
            raise ValueError("incomplete prediction population")
        os.link(temp, output)
    finally:
        os.unlink(temp)
    return count


if __name__ == "__main__":
    p = argparse.ArgumentParser(__doc__)
    p.add_argument("--history", type=Path, required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--split", choices=("dev", "held"), required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    print("prediction rows:", emit(a.history, a.output, a.split, a.sha256), flush=True)
