"""Frozen forecast judge. Run python -m scripts.genesis3_window_grade MEASUREMENTS CLOCK."""

import argparse
import csv
import io
import json
import platform
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from threadpoolctl import threadpool_limits

from backend.security_forecasting import forecast_series
from scripts import genesis3_independent as ref
from scripts.genesis3_adaptive import Forecaster as Adaptive
from scripts.genesis3_direct import Forecaster as Direct
from scripts.genesis3_independent import HORIZONS, digest

PROTOCOL = ref.DOCS / "window_protocol.json"
PROTOCOL_PIN = "9e9aa79dda5b187763b56602c6fc6473bca2442f9e792f93084e980446810849"
CANDIDATE_PIN = "e26639ae30d547c555a504aef43f52955f8833c1045977cc40b50ab2c072ab00"
METHODS = ("candidate", "incumbent", "guarded_direct", "direct", "adaptive", "analogue",
           "online_raw", "seasonal_naive", "weekly_naive", "persistence", "seasonal_median_7")


def prepare(measurements, clock, source):
    def rows(path, pin):
        with path.open("rb") as stream:
            data = stream.read(1_000_000)
        if digest(data) != pin:
            raise ValueError("source mismatch")
        return csv.DictReader(io.StringIO(data.decode("ascii")), strict=True)

    start = datetime(2023, 10, 9, tzinfo=UTC)
    for i, row in zip(range(6718), rows(clock, source["clock_sha256"]), strict=True):
        if int(row["id_time"]) != i or datetime.fromisoformat(row["time"]) != start + timedelta(hours=i):
            raise ValueError("invalid UTC grid")
    values = []
    expected = (i for i in range(6718) if i != 480)
    for i, row in zip(expected, rows(measurements, source["measurement_sha256"]), strict=True):
        if int(row["id_time"]) != i:
            raise ValueError("unexpected measurement gap or reordering")
        if 504 <= i < 6552:
            value = int(row["n_bytes"])
            if not 0 <= value <= 2**53:
                raise ValueError("invalid byte count")
            values.append(float(value))
    return values


def origins(n):
    """Four disjoint six-hour target blocks per week, rotating across all 28 phases."""
    start = (n // 168 - 24) * 168
    if start < 500:
        raise ValueError("insufficient history")
    weeks = np.arange(24)[:, None]
    return start + 168 * weeks + 6 * (weeks % 7 + 7 * np.arange(4))


def request(name, values, candidate):
    if name == "candidate":
        result = candidate(values)
        if set(result) != set(HORIZONS):
            raise ValueError("candidate horizon mismatch")
        return [result[h] for h in HORIZONS]
    if name == "incumbent":
        reports = forecast_series(values, step_seconds=3600, lower_bound=0.0, horizons=HORIZONS)["horizons"]
        return [tuple(reports[f"{3600 * h}s"][k] for k in ("estimate", "lower_90", "upper_90"))
                for h in HORIZONS]
    if name == "guarded_direct":
        return ref.native("opsblaze_guarded_direct", values)
    if name in ("direct", "adaptive", "analogue"):
        model = {"direct": Direct, "adaptive": Adaptive, "analogue": ref.Forecaster}[name]()
    elif name in ("seasonal_naive", "online_raw"):
        model = ref.StandaloneOnlineRaw(period=24, freeze_at=ref.DEV, lower=0.0,
                                        seasonal_naive=name == "seasonal_naive")
    elif name in ("weekly_naive", "persistence", "seasonal_median_7"):
        model = ref.Baseline(name)
    else:
        raise ValueError("unknown method")
    for value in values:
        result = model.update(value)
    return [result[h][name] for h in HORIZONS]


def predict(values, candidate):
    panels = {name: [] for name in METHODS}
    elapsed = {name: [] for name in METHODS}
    cpu = dict.fromkeys(METHODS, 0.0)
    for i, origin in enumerate(origins(len(values)).ravel()):
        for j in range(len(METHODS)):
            name = METHODS[(i + j) % len(METHODS)]
            past = values[origin - 500:origin]
            process, wall = time.process_time(), time.perf_counter()
            forecasts = request(name, past, candidate)
            elapsed[name].append(time.perf_counter() - wall)
            cpu[name] += time.process_time() - process
            panels[name].append(forecasts)
    costs = {
        name: {
            "calls": len(times), "cpu_s": cpu[name], "wall_s": sum(times),
            "p50_ms": float(np.median(times) * 1000),
            "p95_ms": float(np.quantile(times, 0.95) * 1000),
        } for name, times in elapsed.items()
    }
    return panels, costs


def grade(values, panels):
    raw = np.asarray(values, dtype=float)
    if (set(panels) != set(METHODS) or raw.ndim != 1
            or not np.isfinite(raw).all() or np.any(raw < 0)):
        raise ValueError("invalid series or incomplete roster")
    grid = origins(len(raw)).ravel()
    truth = raw[grid[:, None] + np.array(HORIZONS) - 1]
    scale = float(np.abs(np.diff(raw[grid[0] - 500:grid[0]])).mean())
    if scale == 0:
        raise ValueError("undefined training scale")
    scores, blocks = {}, {}
    for name, panel in panels.items():
        triples = np.asarray(panel, dtype=float)
        if triples.shape != (*truth.shape, 3) or not np.isfinite(triples).all():
            raise ValueError("missing or nonfinite forecast")
        point, lo, hi = np.moveaxis(triples, -1, 0)
        if np.any((lo < 0) | (lo > point) | (point > hi)):
            raise ValueError("invalid interval")
        error = np.abs(point - truth)
        gap = np.maximum(0, np.maximum(lo - truth, truth - hi))
        width = hi - lo
        table = np.stack([error, error / scale, gap == 0, width, width + 20 * gap], axis=-1)
        scores[name] = {
            "all": ref.metrics(table),
            "by_horizon": {str(h): ref.metrics(table[:, i]) for i, h in enumerate(HORIZONS)},
        }
        blocks[name] = table[..., [0, 4, 2]].reshape(24, -1, 3).mean(axis=1)
    draws = np.random.default_rng(915933963).integers(0, 24, (4000, 24))
    paired = {}
    for name in METHODS[1:]:
        delta = blocks["candidate"] - blocks[name]
        limits = np.quantile(delta[draws].mean(axis=1), [0.025, 0.975], axis=0)
        paired[name] = {"mae": limits[:, 0].tolist(), "winkler90": limits[:, 1].tolist()}
    coverage = blocks["candidate"][:, 2]
    return {
        "methods": scores, "paired_95": paired, "initial_scale": scale,
        "candidate_coverage_95": np.quantile(coverage[draws].mean(axis=1), [0.025, 0.975]).tolist(),
        "week_means_mae_winkler90_coverage": {k: v.tolist() for k, v in blocks.items()},
        "joint_superiority": all(ci[1] < 0 for pair in paired.values() for ci in pair.values()),
        "calibration_screen": all(0.85 <= row["coverage90"] <= 0.95 for row in (
            scores["candidate"]["all"], *scores["candidate"]["by_horizon"].values()
        )),
    }


def run(measurements, clock):
    def lf(path):
        return digest(Path(path).read_text(encoding="utf-8").encode())

    if lf(PROTOCOL) != PROTOCOL_PIN or lf("scripts/genesis3_window.py") != CANDIDATE_PIN:
        raise ValueError("protocol or candidate mismatch")
    plan = json.loads(PROTOCOL.read_text(encoding="utf-8"))
    pins = ref.sources()
    for path, pin in plan["control_sha256_lf"].items():
        if lf(path) != pin:
            raise ValueError("control mismatch")
        pins[path] = pin
    from scripts.genesis3_window import forecast

    values = prepare(measurements, clock, plan["source"])
    with threadpool_limits(limits=1):
        panels, costs = predict(values, forecast)
        pin = digest(np.asarray([panels[key] for key in METHODS], dtype="<f8").tobytes())
        scores = grade(values, panels)
    no_slower = all(costs["candidate"][key] <= costs["incumbent"][key]
                    for key in ("cpu_s", "wall_s", "p50_ms", "p95_ms"))
    return {
        "protocol_sha256_lf": PROTOCOL_PIN, "candidate_sha256_lf": CANDIDATE_PIN,
        "grader_sha256_lf": lf(__file__), "control_sha256_lf": pins,
        "methods_in_prediction_order": METHODS, "predictions_float64_le_sha256": pin,
        "python": platform.python_version(), "numpy": np.__version__, "costs": costs,
        "cost_screen": no_slower,
        "all_local_screens": no_slower and scores["joint_superiority"] and scores["calibration_screen"],
        "production_eligible": False,
        **scores,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=Path)
    parser.add_argument("clock", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.measurements, args.clock), indent=2, allow_nan=False))
