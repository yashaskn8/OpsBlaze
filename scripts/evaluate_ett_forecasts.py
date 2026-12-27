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
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile

CHANNELS = ("HUFL", "HULL", "MUFL", "MULL", "LUFL", "LULL", "OT")
HORIZONS = (1, 3, 6)
HOUR = timedelta(hours=1)
SOURCE_SHA256 = {
    "dev": "f18de3ad269cef59bb07b5438d79bb3042d3be49bdeecf01c1cd6d29695ee066",
    "held": "a3dc2c597b9218c7ce1cd55eb77b283fd459a1d09d753063f944967dd6b9218b",
}
MAX_CSV_BYTES = 4 * 1024 * 1024
MAX_CSV_ROWS = 20_000
MAX_MODEL_BYTES = 256 * 1024


def _bounded_bytes(path: Path, limit: int) -> bytes:
    with path.open("rb") as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{path.name} exceeds input byte budget")
    return raw


def _load_model(model_file: Path, expected_digest: str | None):
    """Load the exact selected local development source, not a later file revision."""
    raw = _bounded_bytes(model_file, MAX_MODEL_BYTES)
    digest = hashlib.sha256(raw).hexdigest()
    if expected_digest is not None and expected_digest != digest:
        raise ValueError("model source digest mismatch")
    print(f"model_sha256={digest}", file=sys.stderr)
    # Reading and importing the original path twice could run a revision other
    # than the measured bytes. The explicit candidate is standalone Python code;
    # a checksum identifies it but is not an authorization to run unknown code.
    with tempfile.TemporaryDirectory(prefix="ett-candidate-") as folder:
        snapshot = Path(folder) / "model.py"
        snapshot.write_bytes(raw)
        spec = importlib.util.spec_from_file_location("forecast_replay_model", snapshot)
        if spec is None or spec.loader is None:
            raise ValueError("missing model file")
        model = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = model
        spec.loader.exec_module(model)
        return model


def emit(model_file: Path | None, data: Path, split: str, truth: bool, model_digest: str | None = None):
    if split not in SOURCE_SHA256:
        raise ValueError("unknown ETT split")
    if not truth and model_file is None:
        raise ValueError("model file required for predictions")
    expected = {"dev": "ETTh1.csv", "held": "ETTh2.csv"}[split]
    if data.name != expected:
        raise ValueError(f"{split} must use {expected}")
    raw = _bounded_bytes(data, MAX_CSV_BYTES)
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA256[split]:
        raise ValueError("ETT source digest mismatch")
    rows = {}
    for i, row in enumerate(csv.DictReader(io.StringIO(raw.decode("utf-8")))):
        if i >= MAX_CSV_ROWS:
            raise ValueError("ETT source exceeds row budget")
        date = datetime.fromisoformat(row["date"])
        if date in rows:
            raise ValueError("duplicate hourly slot")
        rows[date] = row
    # Data identity is checked first. Truth adjudication never loads model code.
    model = _load_model(model_file, model_digest) if not truth and model_file is not None else None
    first, end = (datetime(2017, 7, 1), datetime(2018, 1, 1)) if split == "dev" else (
        datetime(2018, 1, 1), datetime(2018, 7, 1))
    origins = [first + i * 24 * HOUR for i in range((end - first).days)
               if (first + i * 24 * HOUR).weekday() == 0]
    for origin in origins:
        for channel in CHANNELS:
            history = [float(rows[origin - i * HOUR][channel]) for i in range(119, -1, -1)]
            for scenario in ("complete", "gap_stress"):
                hist = [None if scenario == "gap_stress" and i % 11 == 5 else x for i, x in enumerate(history)]
                forecasts = {} if model is None else model.forecast_series(hist, horizons=HORIZONS, step_seconds=3600,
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
    parser.add_argument("--model-file", type=Path, help="required for predictions; unused for truth")
    parser.add_argument("--model-sha256", help="expected digest of explicitly trusted local model")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "held"), required=True)
    parser.add_argument("--truth", action="store_true")
    args = parser.parse_args()
    if not args.truth and args.model_file is None:
        parser.error("--model-file is required for predictions")
    for record in emit(args.model_file, args.data, args.split, args.truth, args.model_sha256):
        print(json.dumps(record, sort_keys=True, allow_nan=False))
