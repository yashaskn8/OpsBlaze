"""Frozen one-series comparison. Run predict, then score with its printed digest."""

import argparse
import csv
import io
import json
import platform
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from scripts import genesis3_independent as reference
from scripts.genesis3_direct import Forecaster
from scripts.genesis3_independent import HORIZONS, STRIDE, digest, metrics

PROTOCOL = reference.DOCS / "direct_protocol.json"
PLAN = json.loads(PROTOCOL.read_text(encoding="utf-8"))
START = PLAN["calibration_end"]
PRIVATE = Path(".venv/g3-seoul.json")


def sources():
    pins = reference.sources()
    for path in (
        PROTOCOL,
        Path("scripts/genesis3_direct.py"),
        Path(__file__).relative_to(Path.cwd()),
    ):
        pins[path.as_posix()] = digest(path.read_text(encoding="utf-8").encode())
    if (
        pins[PROTOCOL.as_posix()]
        != "9c576a0c7205c725d5fbbb6b1d87db1f151ff75af135922dad31fc5fb3785723"
        or pins["scripts/genesis3_direct.py"] != PLAN["candidate_sha256_lf"]
        or pins["scripts/genesis3_independent.py"] != PLAN["reference_sha256_lf"]
    ):
        raise ValueError("source mismatch")
    return pins


def prepare(path):
    source = PLAN["source"]
    with path.open("rb") as stream:
        raw = stream.read(604299)
    if digest(raw) != source["archive_sha256"]:
        raise ValueError("archive mismatch")
    with ZipFile(io.BytesIO(raw)) as archive:
        data = archive.read(source["csv"])
    if digest(data) != source["csv_sha256"]:
        raise ValueError("CSV mismatch")
    rows = csv.reader(io.StringIO(data.decode("latin1")), strict=True)
    next(rows)
    stamp = datetime(2017, 12, 1)
    values = []
    for row in rows:
        if datetime.strptime(row[0], "%d/%m/%Y").replace(hour=int(row[2])) != stamp:
            raise ValueError("source grid mismatch")
        values.append(int(row[1]))
        stamp += timedelta(hours=1)
    if len(values) != PLAN["end"] or min(values) < 0:
        raise ValueError("invalid series")
    return values


def direct(values, start):
    model = Forecaster(period=24, lower=0.0)
    panel, times = [], []
    cpu, wall = time.process_time(), time.perf_counter()
    for origin, value in enumerate(values, 1):
        begin = time.perf_counter_ns()
        result = model.update(value)
        if start <= origin < len(values) and (origin - start) % STRIDE == 0:
            panel.append([result[h]["direct"] for h in HORIZONS])
        times.append(time.perf_counter_ns() - begin)
    return panel, {
        "cpu_s": time.process_time() - cpu,
        "wall_s": time.perf_counter() - wall,
        "calls": len(times),
        "p50_us": float(np.quantile(times, 0.5)) / 1000,
        "p95_us": float(np.quantile(times, 0.95)) / 1000,
    }


def grade(values, forecasts, *, end=PLAN["end"], start=START):
    """All ten panels must cover the same 20 target weeks, including zeros."""
    series = np.asarray(values, dtype=float)
    if (
        series.shape != (end,)
        or not np.isfinite(series).all()
        or np.any(series < 0)
        or end - start != 20 * 168
        or reference.DEV > start
        or set(forecasts) != {"direct", *reference.METHODS}
    ):
        raise ValueError("series or roster mismatch")
    scale = np.mean(np.abs(np.diff(series[: reference.DEV])))
    if scale <= 0:
        raise ValueError("undefined training scale")
    targets = np.arange(start, end, STRIDE)[:, None] + np.array(HORIZONS) - 1
    truth = series[targets]
    methods, blocks = {}, {}
    for name, panel in forecasts.items():
        predictions = np.asarray(panel, dtype=float)
        if predictions.shape != (*truth.shape, 3) or not np.isfinite(predictions).all():
            raise ValueError("missing or nonfinite prediction")
        point, lo, hi = np.moveaxis(predictions, -1, 0)
        if np.any((lo < 0) | (lo > point) | (point > hi)):
            raise ValueError("interval domain or ordering")
        error = np.abs(truth - point)
        width = hi - lo
        gap = np.maximum(0, np.maximum(lo - truth, truth - hi))
        table = np.stack(
            [error, error / scale, gap == 0, width, width + 20 * gap], axis=-1
        )
        methods[name] = {
            "all": metrics(table),
            "by_horizon": {
                str(h): metrics(table[:, i]) for i, h in enumerate(HORIZONS)
            },
        }
        blocks[name] = table[..., [0, 4]].reshape(20, -1, 2).mean(axis=1)
    draws = np.random.default_rng(20261230).integers(0, 20, (4000, 20))
    paired = {}
    for name in reference.METHODS:
        delta = blocks["direct"] - blocks[name]
        limits = np.quantile(delta[draws].mean(axis=1), [0.025, 0.975], axis=0)
        paired[name] = {
            "delta_mae": limits[:, 0].tolist(),
            "delta_winkler90": limits[:, 1].tolist(),
        }
    return {
        "training_lag1_mae": float(scale),
        "methods": methods,
        "paired_95": paired,
        "joint_superiority": all(
            ci[1] < 0 for pair in paired.values() for ci in pair.values()
        ),
        "week_means_mae_winkler90": {k: v.tolist() for k, v in blocks.items()},
    }


def run(values, pins, *, start, private, output, prediction_sha256):
    series_hash = digest(json.dumps(values, separators=(",", ":")).encode())
    if prediction_sha256 is None:
        with private.open("xb") as out:
            started = datetime.now(UTC).isoformat()
            panels, costs = {}, {}
            panels["direct"], costs["direct"] = direct(values, start)
            for name in reference.METHODS:
                panels[name], costs[name] = reference.replay(name, values, start)
            record = {
                "started_utc": started,
                "finished_utc": datetime.now(UTC).isoformat(),
                "python": platform.python_version(),
                "numpy": np.__version__,
                "source_sha256_lf": pins,
                "series_sha256": series_hash,
                "start": start,
                "forecasts": panels,
                "costs": costs,
            }
            if not sources().items() <= pins.items():
                raise ValueError("scorer changed")
            data = json.dumps(record, allow_nan=False, separators=(",", ":")).encode()
            out.write(data)
        print(digest(data))
        return
    data = private.read_bytes()
    if digest(data) != prediction_sha256:
        raise ValueError("prediction pin mismatch")
    record = json.loads(data)
    if (
        record["source_sha256_lf"] != pins
        or record["series_sha256"] != series_hash
        or record["start"] != start
    ):
        raise ValueError("prediction context mismatch")
    result = grade(values, record.pop("forecasts"), start=start, end=len(values))
    result.update(
        record,
        candidate="direct",
        prediction_sha256=prediction_sha256,
        scored_utc=datetime.now(UTC).isoformat(),
        promotion_eligible=False,
        independent_external_review=False,
    )
    with output.open("x", encoding="utf-8", newline="\n") as out:
        print(json.dumps(result, indent=2, allow_nan=False), file=out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("predict")
    actions.add_parser("score").add_argument("prediction_sha256")
    args = parser.parse_args()
    pins = sources()
    run(
        prepare(PRIVATE.with_suffix(".zip")),
        pins,
        start=START,
        private=PRIVATE,
        output=reference.DOCS / "direct_results.json",
        prediction_sha256=getattr(args, "prediction_sha256", None),
    )


if __name__ == "__main__":
    main()
