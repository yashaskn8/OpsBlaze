"""Development-only interval expansion, scored on the previously exposed UCI replay."""
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

from scripts.qualify_omega_xv_dual_forecast_guard import _inputs, _predictions


def key(row):
    return tuple(row[k] for k in ("dataset", "origin", "channel", "h"))


def truth(path: Path):
    return {key(row): row["actual"] for row in map(json.loads, path.read_bytes().splitlines())}


def fit(root: Path):
    history = root / "dev_history.jsonl"
    digest = hashlib.sha256(history.read_bytes()).hexdigest()
    predicted = list(_predictions(_inputs(history, digest, "dev")))
    actual = truth(root / "dev_truth.jsonl")
    errors = defaultdict(list)
    for row in predicted:
        if row["scenario"] != "native":
            continue
        y = actual[key(row)]
        band = row["candidate"]
        if y is None or band["lower"] is None or not row["scale"]:
            continue
        distance = max(0, band["lower"] - y, y - band["upper"])
        errors[row["h"]].append(distance / row["scale"])
    return {h: sorted(rows)[min(len(rows), math.ceil(.90 * (len(rows) + 1))) - 1]
            for h, rows in errors.items()}


def run(dev: Path, predictions: Path, targets: Path):
    pad = fit(dev)
    actual = truth(targets)
    scores = defaultdict(list)
    for line in predictions.read_bytes().splitlines():
        row = json.loads(line)
        y, scale = actual[key(row)], row["scale"]
        if y is None or not scale:
            continue
        for method in ("incumbent", "candidate", "expanded"):
            band = row["candidate" if method == "expanded" else method]
            if band["lower"] is None:
                continue
            change = pad[row["h"]] * scale if method == "expanded" else 0
            lo, hi = band["lower"] - change, band["upper"] + change
            if row["channel"] != "T1":
                lo = max(0, lo)
            if row["channel"] == "RH_1":
                hi = min(100, hi)
            if not lo <= band["estimate"] <= hi:
                raise ValueError("unordered interval")
            sample = (int(lo <= y <= hi), (hi - lo) / scale,
                      (hi - lo + 20 * max(0, lo - y, y - hi)) / scale)
            for horizon in ("all", row["h"]):
                scores[f"{row['scenario']}/{horizon}/{method}"].append(sample)
    return {"development_padding": pad,
            "by_scenario_horizon_arm": {k: dict(n=len(v), coverage=mean(a), scaled_width=mean(b), winkler=mean(c))
                                         for k, v in scores.items() for a, b, c in [zip(*v, strict=True)]}}


if __name__ == "__main__":
    print(json.dumps(run(*map(Path, sys.argv[1:])), allow_nan=False))
