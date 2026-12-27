"""Offline SKAB fit/calibration and label-free held prediction (never scores held)."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np

from backend.evaluation.multivariate_residual import (
    MAX_ROWS, fit_multivariate_residual, operating_point, scalar_bridge,
)

REV = "b2c0d46c2971dcbfe71e26087b6d231998bb91c2"
SENSORS = (
    "Accelerometer1RMS", "Accelerometer2RMS", "Current", "Pressure",
    "Temperature", "Thermocouple", "Voltage", "Volume Flow RateRMS",
)


def split_ids():
    """Group IDs are filenames from the frozen publisher tree, not row labels."""
    train = ["anomaly-free/anomaly-free.csv"]
    calibration = []
    for group, n in (("valve1", 16), ("valve2", 4)):
        ids = [f"{group}/{i}.csv" for i in range(n)]
        ids.sort(key=lambda k: hashlib.sha256(("opsblaze-wave4-skab-v1:" + k).encode()).digest())
        train.extend(ids[:2*n//3])
        calibration.extend(ids[2*n//3:])
    return train, calibration, [f"other/{i}.csv" for i in range(1, 15)]


def verified_data(root: Path, ids: list[str]) -> None:
    if subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip() != REV:
        raise ValueError("incorrect SKAB source revision")
    for name in ids:
        rel = f"data/{name}"
        path = root / rel
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16_000_000:
            raise ValueError("unexpected SKAB input")
        expected = subprocess.check_output(["git", "-C", str(root), "rev-parse", f"{REV}:{rel}"])
        actual = subprocess.check_output(["git", "-C", str(root), "hash-object", "--no-filters", rel])
        if expected != actual:
            raise ValueError(f"input differs from publisher revision: {rel}")


def load(root: Path, name: str, *, labels: bool):
    # Header and selected columns only. In prediction mode neither label column
    # is selected, parsed, validated, logged, nor passed to modeling code.
    if labels and name.startswith("other/"):
        raise ValueError("held labels reserved for independent adjudication")
    with (root / "data" / name).open(newline="") as fd:
        r = csv.reader(fd, delimiter=";")
        keys = next(r)
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate header")
        cols = [keys.index(s) for s in SENSORS]
        dt = keys.index("datetime")
        label = keys.index("anomaly") if labels and not name.startswith("anomaly-free/") else None
        times, rows, anomaly, segments = [], [], [], [0]
        last = None
        for i, row in enumerate(r):
            if i >= MAX_ROWS:
                raise ValueError("experiment exceeds bound")
            stamp = row[dt]
            at = datetime.fromisoformat(stamp)
            if last is not None:
                delta = (at - last).total_seconds()
                if delta < 0:
                    raise ValueError("time order violation")
                if delta > 30:
                    segments.append(i)
            last = at
            times.append(stamp)
            rows.append([float(row[j]) for j in cols])
            if labels:
                value = float(row[label]) if label is not None else 0.0
                if value not in (0.0, 1.0):
                    raise ValueError("nonbinary fit/calibration label")
                anomaly.append(bool(value))
    if not rows:
        raise ValueError("empty experiment")
    slices = [slice(a, b) for a, b in zip(segments, segments[1:] + [len(rows)], strict=True)]
    return times, np.asarray(rows), np.asarray(anomaly, dtype=bool) if labels else None, slices


def run(root: Path, out: Path) -> None:
    fit, cal, held = split_ids()
    verified_data(root, fit + cal + held)
    out.mkdir(exist_ok=False)
    normal = []
    for name in fit:
        _, x, y, sections = load(root, name, labels=True)
        normal.extend((x[g], ~y[g]) for g in sections)
    model = fit_multivariate_residual(normal)

    def paired(x, sections):
        return np.concatenate([
            np.column_stack((scalar_bridge(x[g]), model.scores(x[g]))) for g in sections
        ])

    scores, truths = [], []
    for name in cal:
        _, x, y, sections = load(root, name, labels=True)
        scores.append(paired(x, sections))
        truths.append(y)
    score, truth = np.concatenate(scores), np.concatenate(truths)
    cuts = [operating_point(score[:, j], truth) for j in range(2)]
    models = {}
    for col, key in enumerate(("incumbent", "candidate")):
        pred = score[:, col] >= cuts[col]
        models[key] = dict(
            cutoff=cuts[col] if math.isfinite(cuts[col]) else None,
            tp=int((pred & truth).sum()), fp=int((pred & ~truth).sum()),
            fn=int((~pred & truth).sum()), tn=int((~pred & ~truth).sum()),
        )
    hashes = {}
    for name in held:
        times, x, _, sections = load(root, name, labels=False)
        flags = paired(x, sections) >= cuts
        dest = out / Path(name).name
        with dest.open("x", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(("datetime", "incumbent", "candidate"))
            w.writerows((t, int(a), int(b)) for t, (a, b) in zip(times, flags, strict=True))
        hashes[dest.name] = hashlib.sha256(dest.read_bytes()).hexdigest()
    receipt = dict(source_revision=REV, fit=fit, calibration=cal, held=held,
                   calibration_confusion=models, prediction_sha256=hashes,
                   promotion_eligible=False, real_world_effect_authorized=False)
    (out / "manifest.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    print("Prediction manifest SHA256:", hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("new_output_directory", type=Path)
    args = p.parse_args()
    run(args.source, args.new_output_directory)
