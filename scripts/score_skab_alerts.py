"""Independently score hash-pinned, row-aligned public SKAB episode predictions."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime
from itertools import zip_longest
from pathlib import Path
from statistics import median

MODELS = ("incumbent", "candidate")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bit(value: str) -> int:
    if value not in {"0", "1", "0.0", "1.0"}:
        raise ValueError("expected explicit binary observation or prediction")
    return int(float(value))


def segment_stats(rows: list[tuple[datetime, int, int]]) -> dict:
    """Page starts outside truth are false starts; overlap and in-event starts differ."""
    tp = fp = tn = fn = false_starts = idx = 0
    events = []
    while idx < len(rows):
        _, actual, predicted = rows[idx]
        tp += actual * predicted
        fp += (1 - actual) * predicted
        tn += (1 - actual) * (1 - predicted)
        fn += actual * (1 - predicted)
        start = predicted and (idx == 0 or not rows[idx - 1][2])
        false_starts += int(bool(start) and not actual)
        if actual:
            if idx == 0 or not rows[idx - 1][1]:
                events.append(
                    {
                        "at": rows[idx][0],
                        "latency": None,
                        "new": False,
                        "carried": False,
                    }
                )
                events[-1]["carried"] = bool(idx and predicted and rows[idx - 1][2])
            if predicted and events[-1]["latency"] is None:
                events[-1]["latency"] = (
                    rows[idx][0] - events[-1]["at"]
                ).total_seconds()
            events[-1]["new"] |= bool(start)
        idx += 1
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "false_starts": false_starts,
        "events": len(events),
        "new_start_events": sum(e["new"] for e in events),
        "carried_in": sum(e["carried"] for e in events),
        "overlap_delays": [e["latency"] for e in events if e["latency"] is not None],
    }


def combine(parts):
    keys = (
        "tp",
        "fp",
        "tn",
        "fn",
        "false_starts",
        "events",
        "new_start_events",
        "carried_in",
    )
    out = {key: sum(p[key] for p in parts) for key in keys}
    out["overlap_delays"] = [delay for p in parts for delay in p["overlap_delays"]]
    tp, fp, tn, fn = (out[k] for k in keys[:4])

    def ratio(p, q):
        return p / q if q else None

    out.update(
        precision=ratio(tp, tp + fp),
        recall=ratio(tp, tp + fn),
        fpr=ratio(fp, fp + tn),
        f1=ratio(2 * tp, 2 * tp + fp + fn),
        overlap_events=len(out["overlap_delays"]),
        median_seconds_to_overlap=median(out["overlap_delays"])
        if out["overlap_delays"]
        else None,
    )
    return out


def run(truth_path: Path, predicted_path: Path):
    with (
        truth_path.open(newline="", encoding="utf-8-sig") as tf,
        predicted_path.open(newline="", encoding="utf-8") as pf,
    ):
        truths = csv.DictReader(tf, delimiter=";")
        preds = csv.DictReader(pf)
        if set(preds.fieldnames or ()) != {"datetime", *MODELS}:
            raise ValueError("unexpected prediction schema")
        parts = {model: [] for model in MODELS}
        segment = {model: [] for model in MODELS}
        prev = None
        for truth, pred in zip_longest(truths, preds):
            if truth is None or pred is None or truth["datetime"] != pred["datetime"]:
                raise ValueError("alignment mismatch")
            t = datetime.fromisoformat(truth["datetime"])
            if prev is not None and t < prev:
                raise ValueError("noncausal ordering")
            if prev is not None and (t - prev).total_seconds() > 30:
                for m in MODELS:
                    parts[m].append(segment_stats(segment[m]))
                    segment[m] = []
            for m in MODELS:
                segment[m].append((t, bit(truth["anomaly"]), bit(pred[m])))
            prev = t
        if prev is None:
            raise ValueError("empty run")
        for m in MODELS:
            parts[m].append(segment_stats(segment[m]))
    return {m: combine(parts[m]) for m in MODELS}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("truth", type=Path)
    p.add_argument("predictions", type=Path)
    p.add_argument(
        "manifest", type=Path, help="JSON filename -> SHA256, written before outcomes"
    )
    args = p.parse_args()
    manifest = json.loads(args.manifest.read_text())
    names = {f"{i}.csv" for i in range(1, 15)}
    if (
        set(manifest) != names
        or {q.name for q in args.truth.glob("*.csv")} != names
        or {q.name for q in args.predictions.glob("*.csv")} != names
    ):
        raise ValueError("frozen 14-run population mismatch")
    for n in names:
        if digest(args.predictions / n) != manifest[n]:
            raise ValueError("prediction hash mismatch before opening labels")
    results = {n: run(args.truth / n, args.predictions / n) for n in sorted(names)}
    print(
        json.dumps(
            {
                "run": results,
                "pooled": {
                    m: combine([r[m] for r in results.values()]) for m in MODELS
                },
                "predictions": manifest,
                "truth_sha256": {n: digest(args.truth / n) for n in sorted(names)},
            },
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
