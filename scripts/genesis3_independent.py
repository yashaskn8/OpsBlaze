"""One-site chronological forecast comparison. See forecast_protocol.json.

From the repository root place the pinned public ZIP in .venv/genesis3_independent.zip.
Run python -m scripts.genesis3_independent predict once. Pass its printed SHA-256
to python -m scripts.genesis3_independent score SHA256. Only the aggregate is public.
"""

import argparse
import csv
import hashlib
import io
import json
import platform
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import fmean, median
from zipfile import ZipFile

import numpy as np

from backend.evaluation.direct_forecast_guard import forecast_guarded_direct
from backend.evaluation.genesis2_online_raw import RawResidualRank, StandaloneOnlineRaw
from backend.security_forecasting import forecast_series
from scripts.genesis3_forecast import HORIZONS, Forecaster

DOCS = Path("docs/engineering/titan_genesis_iii")
PROTOCOL = DOCS / "forecast_protocol.json"
PRIVATE = Path(".venv/genesis3_independent.json")
PINS = {
    PROTOCOL.as_posix(): "3327ab11605e727c41580573cd90d0408991dc9a539af5e8cf2d9ad8637c4bc2",
    "scripts/genesis3_forecast.py": "5fab6ae85e6a2a0e5da24417afad218102facabd3e173c8eca18bbcff287864d",
    "backend/evaluation/genesis_adaptive_forecast.py": "52ab8deff09b23442f4728e2f1eba4d7b6148c1e54cebe7a168a90bf1991af8a",
    "backend/evaluation/genesis2_online_raw.py": "3dd08fcd76218c31b82fbc9f23ba808a5dec5dc9d7e97edad19a346e67ed42ee",
    "backend/security_forecasting.py": "2b1c390976b6d463d7def5fab89e39785aa8fc5540214c3fbce5b09a91671d8b",
    "backend/evaluation/direct_forecast_guard.py": "7cbd3c03ac9be97b8e1da337266e3db6a6a929421f0fc389d9a4fecb227130cb",
}
PLAN = json.loads(PROTOCOL.read_text(encoding="utf-8"))
METHODS = PLAN["methods"]
STRIDE = PLAN["stride"]
DEV = PLAN["dev_end"]
START = PLAN["calibration_end"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def project(lines, hours):
    """The source represents gauges. Each finished hour has six measurements."""
    zones = [[], [], []]
    rows = csv.reader(lines, strict=True)
    stamp = datetime(2017, 1, 1)
    for _ in range(hours):
        block = []
        for _ in range(6):
            row = next(rows, [])
            if len(row) != 9 or datetime.strptime(row[0], "%m/%d/%Y %H:%M") != stamp:
                raise ValueError("incomplete, reordered or malformed source")
            values = tuple(map(float, row[6:]))
            if not all(0 <= value <= 1e100 for value in values):
                raise ValueError("invalid power reading")
            block.append(values)
            stamp += timedelta(minutes=10)
        for zone, readings in zip(zones, zip(*block, strict=True), strict=True):
            zone.append(fmean(readings))
    if next(rows, None) is not None:
        raise ValueError("unexpected extra row")
    return zones


def prepare(path):
    source = PLAN["source"]
    with path.open("rb") as stream:
        raw = stream.read(1_401_689)
    if digest(raw) != source["archive_sha256"]:
        raise ValueError("archive pin mismatch")
    with ZipFile(io.BytesIO(raw)) as archive:
        data = archive.read(source["csv"])
    if digest(data) != source["csv_sha256"]:
        raise ValueError("measurement pin mismatch")
    lines = io.StringIO(data.decode("ascii"))
    next(lines)  # Exact header and column order are covered by the CSV pin.
    return project(lines, PLAN["end"])


class Baseline:
    """Simple points with the same horizon-specific interval calibration."""

    def __init__(self, name):
        self.name = name
        self.history = deque(maxlen=168)
        self.residuals = {h: RawResidualRank() for h in HORIZONS}
        self.pending = {h: deque() for h in HORIZONS}

    def update(self, actual):
        self.history.append(actual)
        results = {}
        for h in HORIZONS:
            errors, issued = self.residuals[h], self.pending[h]
            if len(issued) == h:
                errors.observe(abs(actual - issued.popleft()))
            point = actual
            if self.name == "rolling_mean_24":
                point = fmean(list(self.history)[-24:])
            elif len(self.history) == 168:
                if self.name == "weekly_naive":
                    point = self.history[h - 1]
                elif self.name == "seasonal_median_7":
                    point = median(self.history[h - 1 + 24 * i] for i in range(7))
            issued.append(point)
            results[h] = {self.name: (point, *errors.interval(point, 0.0))}
        return results


def native(name, past):
    if name == "opsblaze_incumbent":
        reports = forecast_series(
            past,
            step_seconds=3600,
            horizons=HORIZONS,
            seasonal_period=24,
            lower_bound=0.0,
        )["horizons"]
        return [
            tuple(
                reports[f"{h * 3600}s"][key]
                for key in ("estimate", "lower_90", "upper_90")
            )
            for h in HORIZONS
        ]
    reports = forecast_guarded_direct(past, period=24, horizons=HORIZONS, lower=0.0)
    return [
        tuple(reports[h][key] for key in ("estimate", "lower", "upper"))
        for h in HORIZONS
    ]


def replay(name, values, start):
    """A method sees only a scalar or a copy of the observable prefix."""
    if name not in METHODS:
        raise ValueError("unknown forecast method")
    if name == "analogue":
        model = Forecaster(period=24, lower=0.0)
    elif name in {"online_raw", "seasonal_naive"}:
        model = StandaloneOnlineRaw(
            period=24, lower=0.0, freeze_at=DEV, seasonal_naive=name == "seasonal_naive"
        )
    elif name.startswith("opsblaze"):
        model = None
    else:
        model = Baseline(name)
    answers, elapsed = [], []
    cpu, wall = time.process_time(), time.perf_counter()
    for origin, actual in enumerate(values, 1):
        requested = start <= origin < len(values) and (origin - start) % STRIDE == 0
        if model is None and not requested:
            continue
        begin = time.perf_counter_ns()
        if model is None:
            answers.append(native(name, values[max(0, origin - 360) : origin]))
        else:
            result = model.update(actual)
            if requested:
                answers.append([result[h][name] for h in HORIZONS])
        elapsed.append(time.perf_counter_ns() - begin)
    costs = {
        "cpu_s": time.process_time() - cpu,
        "wall_s": time.perf_counter() - wall,
        "calls": len(elapsed),
        "p50_us": float(np.quantile(elapsed, 0.50)) / 1000,
        "p95_us": float(np.quantile(elapsed, 0.95)) / 1000,
    }
    return answers, costs


def metrics(table):
    error, scaled, covered, width, winkler = np.moveaxis(table, -1, 0)
    return {
        "n": error.size,
        "mae": float(error.mean()),
        "mase": float(scaled.mean()),
        "rmse": float(np.sqrt(np.mean(error**2))),
        "coverage90": float(covered.mean()),
        "mean_width": float(width.mean()),
        "winkler90": float(winkler.mean()),
    }


def grade(values, forecasts, *, dev=DEV, start=START):
    """Keep all zones in each block. Resample target weeks, never individual rows."""
    values = np.asarray(values, dtype=float)
    if (
        set(forecasts) != set(METHODS)
        or values.ndim != 2
        or values.shape[0] != 3
        or not 2 <= dev <= start < values.shape[1]
        or (values.shape[1] - start) % 168
        or not np.isfinite(values).all()
    ):
        raise ValueError("incomplete method, zone or week roster")
    scales = np.mean(np.abs(np.diff(values[:, :dev])), axis=1)
    if np.any(scales <= 0):
        raise ValueError("undefined training scale")
    origins = np.arange(start, values.shape[1], STRIDE)
    targets = origins[:, None] + np.array(HORIZONS) - 1
    truth = values[:, targets]
    weeks = (values.shape[1] - start) // 168
    methods, blocks = {}, {}
    for name, panel in forecasts.items():
        panel = np.asarray(panel, dtype=float)
        if panel.shape != (*truth.shape, 3) or not np.isfinite(panel).all():
            raise ValueError("missing or nonfinite prediction")
        point, lo, hi = np.moveaxis(panel, -1, 0)
        if np.any((lo < 0) | (lo > point) | (point > hi)):
            raise ValueError("interval order or domain violation")
        error = np.abs(truth - point)
        width = hi - lo
        outside = np.maximum(np.maximum(lo - truth, truth - hi), 0)
        table = np.stack(
            [
                error,
                error / scales[:, None, None],
                outside == 0,
                width,
                width + 20 * outside,
            ],
            axis=-1,
        )
        methods[name] = {
            "all": metrics(table),
            "by_horizon": {
                str(h): metrics(table[:, :, i]) for i, h in enumerate(HORIZONS)
            },
            "by_zone": {str(i + 1): metrics(zone) for i, zone in enumerate(table)},
        }
        # Stride six divides a week and the last horizon is six. No target
        # crosses the end of its origin week on this exact request grid.
        blocks[name] = table[..., [0, 4]].reshape(3, weeks, -1, 2).mean(axis=(0, 2))
    draws = np.random.default_rng(20261229).integers(0, weeks, size=(4000, weeks))
    candidate = PLAN["candidate"]
    paired = {}
    for name in METHODS:
        if name == candidate:
            continue
        delta = blocks[candidate] - blocks[name]
        bounds = np.quantile(delta[draws].mean(axis=1), [0.025, 0.975], axis=0)
        paired[name] = {
            "delta_mae": bounds[:, 0].tolist(),
            "delta_winkler90": bounds[:, 1].tolist(),
        }
    return {
        "target_week_blocks": weeks,
        "slots_per_method": truth.size,
        "training_lag1_mae": scales.tolist(),
        "methods": methods,
        "paired_95": paired,
        "joint_superiority": all(
            ci[1] < 0 for pair in paired.values() for ci in pair.values()
        ),
        "week_means_mae_winkler90": {
            name: block.tolist() for name, block in blocks.items()
        },
    }


def sources():
    """Pin UTF-8 source using LF line endings for portability."""
    hashes = {
        path: digest(Path(path).read_text(encoding="utf-8").encode())
        for path in [*PINS, "scripts/genesis3_independent.py"]
    }
    if any(hashes[path] != pin for path, pin in PINS.items()):
        raise ValueError("frozen source mismatch")
    return hashes


def predict(values, pins):
    run = {
        "started_utc": datetime.now(UTC).isoformat(),
        "source_sha256_lf": pins,
        "python": platform.python_version(),
        "numpy": np.__version__,
        "platform": platform.system(),
        "series_sha256": digest(json.dumps(values, separators=(",", ":")).encode()),
        "costs_by_zone": {},
        "forecasts": {},
    }
    for name in METHODS:
        results = [replay(name, zone, START) for zone in values]
        run["forecasts"][name] = [panel for panel, _ in results]
        run["costs_by_zone"][name] = [cost for _, cost in results]
    if sources() != pins:
        raise ValueError("source changed during replay")
    run["finished_utc"] = datetime.now(UTC).isoformat()
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("predict")
    actions.add_parser("score").add_argument("prediction_sha256")
    args = parser.parse_args()
    pins = sources()
    values = prepare(PRIVATE.with_suffix(".zip"))
    if args.action == "predict":
        # Claim the only local output before the first update, even on failure.
        with PRIVATE.open("xb") as stream:
            data = json.dumps(
                predict(values, pins), allow_nan=False, separators=(",", ":")
            ).encode()
            stream.write(data)
        print(digest(data))
        return
    data = PRIVATE.read_bytes()
    if digest(data) != args.prediction_sha256:
        raise ValueError("prediction pin mismatch")
    run = json.loads(data)
    if pins != run["source_sha256_lf"] or run["series_sha256"] != digest(
        json.dumps(values, separators=(",", ":")).encode()
    ):
        raise ValueError("source or input changed before adjudication")
    result = grade(values, run.pop("forecasts"))
    result.update(
        run,
        protocol=PROTOCOL.as_posix(),
        prediction_sha256=args.prediction_sha256,
        scored_utc=datetime.now(UTC).isoformat(),
        candidate=PLAN["candidate"],
        promotion_eligible=False,
        independent_external_review=False,
    )
    with (DOCS / "forecast_results.json").open(
        "x", encoding="utf-8", newline="\n"
    ) as out:
        print(json.dumps(result, indent=2, allow_nan=False), file=out)


if __name__ == "__main__":
    main()
