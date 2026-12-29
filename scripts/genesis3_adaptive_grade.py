"""Five-region locked forecast study. Run predict, then score with its digest."""

import argparse
import io
import json
import platform
import time
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from scripts import genesis3_direct_grade as prior
from scripts import genesis3_independent as ref
from scripts.genesis3_adaptive import Forecaster
from scripts.genesis3_independent import HORIZONS, START, STRIDE, digest, metrics

PROTOCOL = ref.DOCS / "adaptive_protocol.json"
PRIVATE = Path(".venv/g3-replication.json")
PLAN = json.loads(PROTOCOL.read_text(encoding="utf-8"))
CONTROLS = (*ref.METHODS, "direct", "fixed_mean")
STATES = PLAN["states"]
HOURS = ref.PLAN["end"]


def sources():
    pins = prior.sources()
    for path in (
        PROTOCOL,
        Path("scripts/genesis3_adaptive.py"),
        Path("scripts/genesis3_adaptive_grade.py"),
    ):
        pins[path.as_posix()] = digest(path.read_text(encoding="utf-8").encode())
    if (
        pins[PROTOCOL.as_posix()]
        != "b50d6acdc8a7586dc438cb419d7e63ca71e3f00c6143ad40230b9ecbf07e1ff3"
        or pins["scripts/genesis3_direct_grade.py"]
        != "73f3b76e6059e4421c2d942a082c68a4b9becf1bcbba84da7c1f94ca6ad38a5c"
        or pins["scripts/genesis3_adaptive.py"]
        != "d9f22b075d1428d8491b54f0c16d0b2fe9c81b601386285eea6169144e72f6de"
    ):
        raise ValueError("source mismatch")
    return pins


def prepare(path):
    source = PLAN["source"]
    with path.open("rb") as stream:
        raw = stream.read(5770527)
    if digest(raw) != source["archive_sha256"]:
        raise ValueError("archive mismatch")
    with ZipFile(io.BytesIO(raw)) as archive:
        data = archive.read(source["member"])
    if digest(data) != source["member_sha256"]:
        raise ValueError("series file mismatch")
    rows = [r for r in data.decode("latin1").splitlines() if r and r[0] not in "#@"]
    series = []
    for i, (state, row) in enumerate(zip(STATES, rows, strict=True), 1):
        key, values = row.rsplit(":", 1)
        if key != f"T{i}:{state}:2002-01-01 00-00-00":
            raise ValueError("wrong region or origin")
        hours = np.asarray(values.split(",")[210384:227856], dtype=float).reshape(
            HOURS, 2
        )
        if not np.isfinite(hours).all() or np.any(hours < 0):
            raise ValueError("invalid energy observation")
        series.append(hours.sum(axis=1).tolist())
    return series


def stream(values):
    model = Forecaster(period=24, lower=0.0)
    panel, times = [], []
    cpu, wall = time.process_time(), time.perf_counter()
    for origin, value in enumerate(values, 1):
        begin = time.perf_counter_ns()
        result = model.update(value)
        if START <= origin < HOURS and (origin - START) % STRIDE == 0:
            panel.append([result[h]["adaptive"] for h in HORIZONS])
        times.append(time.perf_counter_ns() - begin)
    return panel, {
        "cpu_s": time.process_time() - cpu,
        "wall_s": time.perf_counter() - wall,
        "calls": len(times),
        "p50_us": float(np.quantile(times, 0.5)) / 1000,
        "p95_us": float(np.quantile(times, 0.95)) / 1000,
    }


def grade(values, forecasts):
    series = np.asarray(values, dtype=float)
    if (
        series.shape != (len(STATES), HOURS)
        or not np.isfinite(series).all()
        or np.any(series < 0)
        or set(forecasts) != {"adaptive", *CONTROLS}
    ):
        raise ValueError("incomplete series or roster")
    scales = np.abs(np.diff(series[:, : ref.DEV], axis=1)).mean(axis=1)
    if np.any(scales <= 0):
        raise ValueError("undefined training scale")
    targets = np.arange(START, HOURS, STRIDE)[:, None] + np.array(HORIZONS) - 1
    truth = series[:, targets]
    methods, blocks = {}, {}
    for name, panel in forecasts.items():
        triples = np.asarray(panel, dtype=float)
        if triples.shape != (*truth.shape, 3) or not np.isfinite(triples).all():
            raise ValueError("incomplete or nonfinite forecasts")
        point, lo, hi = np.moveaxis(triples, -1, 0)
        if np.any((lo < 0) | (lo > point) | (point > hi)):
            raise ValueError("invalid interval")
        error = np.abs(point - truth)
        outside = np.maximum(0, np.maximum(lo - truth, truth - hi))
        width = hi - lo
        winkler = width + 20 * outside
        table = np.stack(
            [error, error / scales[:, None, None], outside == 0, width, winkler],
            axis=-1,
        )
        scaled = table[..., [0, 4]] / scales[:, None, None, None]
        blocks[name] = scaled.reshape(len(STATES), 20, -1, 2).mean(axis=(0, 2))
        methods[name] = {
            "all": metrics(table),
            "scaled_winkler90": float(scaled[..., 1].mean()),
            "by_state": {
                state: metrics(row) for state, row in zip(STATES, table, strict=True)
            },
            "by_horizon": {
                str(h): metrics(table[:, :, i]) for i, h in enumerate(HORIZONS)
            },
        }
    draws = np.random.default_rng(20261231).integers(0, 20, (4000, 20))
    paired = {}
    for name in CONTROLS:
        delta = blocks["adaptive"] - blocks[name]
        limits = np.quantile(delta[draws].mean(axis=1), [0.025, 0.975], axis=0)
        paired[name] = {
            "delta_mase": limits[:, 0].tolist(),
            "delta_scaled_winkler90": limits[:, 1].tolist(),
        }
    return {
        "training_lag1_mae": scales.tolist(),
        "methods": methods,
        "paired_95": paired,
        "joint_superiority": all(
            ci[1] < 0 for pair in paired.values() for ci in pair.values()
        ),
        "week_means_scaled_losses": {k: v.tolist() for k, v in blocks.items()},
    }


def predict(values):
    forecasts, costs = {}, {}
    for method in ("adaptive", "direct", *ref.METHODS):
        results = []
        for zone in values:
            if method == "adaptive":
                results.append(stream(zone))
            elif method == "direct":
                results.append(prior.direct(zone, START))
            else:
                results.append(ref.replay(method, zone, START))
        forecasts[method] = [p for p, _ in results]
        costs[method] = [c for _, c in results]
    cpu, wall = time.process_time(), time.perf_counter()
    forecasts["fixed_mean"] = np.mean(
        [forecasts[k] for k in ("direct", "analogue", "online_raw")], axis=0
    ).tolist()
    costs["fixed_mean_combination_only"] = {
        "cpu_s": time.process_time() - cpu,
        "wall_s": time.perf_counter() - wall,
    }
    return forecasts, costs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("predict")
    actions.add_parser("score").add_argument("prediction_sha256")
    args = parser.parse_args()
    pins = sources()
    values = prepare(PRIVATE.with_suffix(".zip"))
    series_hash = digest(json.dumps(values, separators=(",", ":")).encode())
    if args.action == "predict":
        with PRIVATE.open("xb") as out:
            started = datetime.now(UTC).isoformat()
            forecasts, costs = predict(values)
            record = {
                "started_utc": started,
                "finished_utc": datetime.now(UTC).isoformat(),
                "python": platform.python_version(),
                "numpy": np.__version__,
                "source_sha256_lf": pins,
                "series_sha256": series_hash,
                "forecasts": forecasts,
                "costs": costs,
            }
            if sources() != pins:
                raise ValueError("source changed during replay")
            data = json.dumps(record, allow_nan=False, separators=(",", ":")).encode()
            out.write(data)
        print(digest(data))
        return
    data = PRIVATE.read_bytes()
    if digest(data) != args.prediction_sha256:
        raise ValueError("prediction pin mismatch")
    record = json.loads(data)
    if record["source_sha256_lf"] != pins or record["series_sha256"] != series_hash:
        raise ValueError("prediction context mismatch")
    result = grade(values, record.pop("forecasts"))
    result.update(
        record,
        candidate="adaptive",
        prediction_sha256=args.prediction_sha256,
        scored_utc=datetime.now(UTC).isoformat(),
        promotion_eligible=False,
        independent_external_review=False,
    )
    with (ref.DOCS / "adaptive_results.json").open(
        "x", encoding="utf-8", newline="\n"
    ) as out:
        print(json.dumps(result, indent=2, allow_nan=False), file=out)


if __name__ == "__main__":
    main()
