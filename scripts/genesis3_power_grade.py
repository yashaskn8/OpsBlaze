"""Offline transfer grade. Supply the pinned public ZIP as .venv/g3-power.zip.

Run python -m scripts.genesis3_power_grade predict, then use the printed digest
as the argument instead of predict. Only the aggregate output belongs in Git.
"""

import csv
import hashlib
import io
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from time import process_time
from zipfile import ZipFile

import numpy as np
from threadpoolctl import threadpool_limits

from scripts.genesis3_anomaly import predict
from scripts.predict_genesis2_fast_reference import evaluate as baseline
from scripts.score_smd_subspace_pairs import evaluate

PLAN = Path("docs/engineering/titan_genesis_iii/anomaly_protocol.json")
ZIP = Path(".venv/g3-power.zip")
PREDICTIONS = Path(".venv/g3-power-predictions.npz")
ZIP_PIN = "5f2054bf82bb5f54af53676d76df39b4b6e8188ebaeb90cc30394b19c79a409e"
STATIONS = ("station1_normal", "station2_medium", "station3_high")
FIELDS = ("timestamp", "sample_id", "is_interpolated", "voltage_V", "current_A",
          "power_W", "frequency_Hz", "power_factor")
BLOCK = 43_200
ROWS = 14 * BLOCK


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def rows(archive, station, fields):
    name = f"controlled-fault-benchmark-v1.0/{station}_features.csv"
    with archive.open(name) as src:
        reader = csv.reader(io.TextIOWrapper(src, encoding="utf-8-sig", newline=""), strict=True)
        header = next(reader)
        if any(header.count(f) != 1 for f in fields):
            raise ValueError("ambiguous station schema")
        indices = [header.index(f) for f in fields]
        for row in reader:
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError("invalid station row")
            yield [row[i] for i in indices]


def project(samples, count):
    values = np.full((count, 5), np.nan)
    for i, (timestamp, index, interpolated, *gauges) in enumerate(samples):
        stamp = datetime.fromisoformat(timestamp)
        if i == 0:
            start = stamp
        if (i >= count or int(index) != i + 1 or stamp != start + timedelta(seconds=i)
                or interpolated not in ("0", "1") or len(gauges) != 5):
            raise ValueError("invalid station grid")
        # Linear interpolation may use the next measurement. Treat those rows
        # as missing and never expose that quality flag as a predictor.
        for j, raw in enumerate(gauges):
            if interpolated == "1" or not raw.strip():
                if i == 0:
                    raise ValueError("unobserved first row")
                values[i, j] = values[i - 1, j]
            else:
                values[i, j] = float(raw)
    if not np.isfinite(values).all():
        raise ValueError("invalid or incomplete power roster")
    return values


def generate(archive, methods):
    output = {}
    for station in STATIONS:
        x = project(rows(archive, station, FIELDS), ROWS)
        fit, cal, *blocks = np.split(x, 14)
        for name in methods:
            begin = process_time()
            parts = []
            for block in blocks:
                if name == "signed_root":
                    scores, flags, _ = predict(fit, cal, block)
                else:
                    _, scores, _, flags, _, _ = baseline(name, fit, cal, block)
                if (scores.shape != (BLOCK,) or flags.shape != scores.shape
                        or not np.isfinite(scores).all() or flags.dtype != bool):
                    raise ValueError("missing or invalid predictions")
                parts.append((scores, flags))
            key = f"{station}_{name}"
            output[key + "_cpu"] = process_time() - begin
            output[key + "_scores"], output[key + "_flags"] = (
                np.concatenate(items) for items in zip(*parts, strict=True)
            )
    with PREDICTIONS.open("xb") as dst:
        np.savez(dst, **output)
    return digest(PREDICTIONS)


def summarize(truth, scores, flags):
    if (truth.ndim != 1 or truth.shape != scores.shape or truth.shape != flags.shape
            or truth.dtype != bool or flags.dtype != bool):
        raise ValueError("unpaired binary observations")
    stats = evaluate(truth, scores, flags)
    delays = stats["new_start_delays_samples"]
    starts = int(np.count_nonzero(flags & ~np.r_[False, flags[:-1]]))
    return {
        **{k: stats[k] for k in ("tp", "fp", "tn", "fn", "average_precision", "roc_auc", "fpr", "f1")},
        "prevalence": float(truth.mean()), "hits": len(delays),
        "misses": stats["episodes"] - len(delays), "starts": starts,
        "outside": stats["false_starts_outside_truth"],
        "duplicates": stats["duplicate_starts_within_episode"],
        "strict_event_f1": 2 * len(delays) / (stats["episodes"] + starts),
        "median_hit_delay_s": float(np.median(delays)) if delays else None,
    }


def grade(archive, methods, pin):
    if digest(PREDICTIONS) != pin:
        raise ValueError("prediction archive changed")
    results = {}
    with np.load(PREDICTIONS, allow_pickle=False) as predictions:
        for station in STATIONS:
            labels = [v for v, in rows(archive, station, ("anomaly",))]
            if len(labels) != ROWS or set(labels) != {"0", "1"}:
                raise ValueError("invalid truth")
            y = np.asarray(labels) == "1"
            result = {"fit_positives": int(y[:BLOCK].sum()),
                      "cal_positives": int(y[BLOCK:2 * BLOCK].sum())}
            for name in methods:
                key = f"{station}_{name}"
                result[name] = summarize(y[2 * BLOCK:], predictions[key + "_scores"], predictions[key + "_flags"])
                result[name]["cpu_s"] = float(predictions[key + "_cpu"])
            results[station] = result
    summary = {}
    for name in methods:
        records = [station[name] for station in results.values()]
        totals = {k: sum(r[k] for r in records) for k in (
            "tp", "fp", "tn", "fn", "hits", "misses", "outside", "duplicates", "starts", "cpu_s",
        )}
        summary[name] = {
            **totals,
            "macro_ap": sum(r["average_precision"] for r in records) / len(records),
            "strict_event_f1": 2 * totals["hits"] / (totals["hits"] + totals["misses"] + totals["starts"]),
            "fpr": totals["fp"] / (totals["fp"] + totals["tn"]),
        }
    candidate = summary["signed_root"]
    controls = [summary[name] for name in methods if name != "signed_root"]
    passed = (candidate["macro_ap"] > max(c["macro_ap"] for c in controls)
              and candidate["strict_event_f1"] > max(c["strict_event_f1"] for c in controls)
              and candidate["fpr"] <= max(controls, key=lambda c: c["macro_ap"])["fpr"])
    return {"stations": results, "summary": summary, "joint_gate": passed,
            "promotion_eligible": False, "predictions_sha256": pin, "zip_sha256": ZIP_PIN,
            "protocol_lf_sha256": lf_hash(PLAN), "scorer_lf_sha256": lf_hash(Path(__file__)),
            "preprocessing": "Forward carry instead of publisher interpolation. CPU includes 12 repeated fits per station."}


def lf_hash(path):
    return hashlib.sha256(path.read_text(encoding="utf8").encode()).hexdigest()


def main(arg):
    plan = json.loads(PLAN.read_bytes())
    if (lf_hash(PLAN) != "ba6e0d3ad1c05b4b85166981df6edf1e1fde55041010d02a913190a86c20c9c7"
            or lf_hash(Path("scripts/genesis3_anomaly.py")) != plan["candidate_lf_sha256"]
            or digest(ZIP) != ZIP_PIN):
        raise ValueError("protocol, method or publisher input changed")
    methods = plan["baselines"] + [plan["candidate"]]
    with ZipFile(ZIP) as archive, threadpool_limits(limits=1):
        if arg == "predict":
            print(generate(archive, methods))
        else:
            print(json.dumps(grade(archive, methods, arg), indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main(sys.argv[1])
