"""Second, predeclared supervised transfer check; evaluation assets never enter fitting."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.multiscale_stream import (
    ewma,
    multiscale_features,
    prior_percentile,
)
from scripts.run_omega_xiii_nab import score, source_revision


def read_series(root, name, windows, feature_fn=None):
    with (root / "data" / name).open() as f:
        rows = list(csv.DictReader(f))
    times = (
        np.asarray([r["timestamp"] for r in rows], dtype="datetime64[us]").astype(
            "int64"
        )
        / 1e6
    )
    order = np.argsort(times, kind="stable")
    times = times[order]
    x = np.asarray([float(r["value"]) for r in rows])[order]
    truth = np.zeros(len(x), dtype=np.int8)
    bounds = []
    for a, b in windows:
        lo, hi = (np.datetime64(v, "us").astype("int64") / 1e6 for v in (a, b))
        i, j = times.searchsorted(lo), times.searchsorted(hi, side="right") - 1
        if i <= j:
            truth[i : j + 1] = 1
            bounds.append((int(i), int(j)))
    return {
        "id": name,
        "times": times,
        "windows": bounds,
        "truth": truth,
        "x": multiscale_features(x) if feature_fn is None else feature_fn(x, times),
    }


def val_utility(rows, index, threshold):
    total = np.zeros(4, dtype=int)
    detected = 0
    win = 0
    fp_alert = 0
    days = 0.0
    for row in rows:
        y = row["truth"]
        p = row["scores"][:, index] >= threshold
        total += [
            np.count_nonzero(p & (y == 1)),
            np.count_nonzero(p & (y == 0)),
            np.count_nonzero(~p & (y == 0)),
            np.count_nonzero(~p & (y == 1)),
        ]
        starts = np.flatnonzero(p & ~np.r_[False, p[:-1]])
        fp_alert += int((y[starts] == 0).sum())
        for a, b in row["windows"]:
            j = starts.searchsorted(a)
            detected += int(j < len(starts) and starts[j] <= b)
        win += len(row["windows"])
        days += (row["times"][-1] - row["times"][0]) / 86400
    tp, fp, tn, fn = total
    pt = 2 * tp / max(1, 2 * tp + fn + fp)
    ev = detected / max(1, win)
    rate = fp_alert / max(0.001, days)
    fpr = fp / max(1, fp + tn)
    return {
        "point_f1": float(pt),
        "event_recall": float(ev),
        "false_alert_starts_per_day": float(rate),
        "point_fpr": float(fpr),
        "utility": float(2 * pt * ev / max(1e-9, pt + ev)),
    }


def fit_occupancy_model(train):
    """Fit the shared occupancy learner strictly on complete development assets."""
    model = HistGradientBoostingClassifier(
        max_iter=60,
        max_leaf_nodes=12,
        min_samples_leaf=80,
        learning_rate=0.07,
        l2_regularization=2,
        class_weight="balanced",
        random_state=42,
        early_stopping=False,
    )
    model.fit(
        np.concatenate([r["x"] for r in train]),
        np.concatenate([r["truth"] for r in train]),
    )
    return model


def main():
    p = argparse.ArgumentParser()
    p.add_argument("nab", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--online-rank",
        action="store_true",
        help="Predeclared adaptive scale experiment (no evaluation asset labels)",
    )
    args = p.parse_args()
    revision = source_revision(args.nab)
    labels = json.loads((args.nab / "labels/combined_windows.json").read_text())
    report = json.loads(
        (ROOT / "docs/engineering/TITAN_OMEGA_XII_NAB_RECALL_RECOVERY.json").read_text()
    )
    testids = {r["series_id"] for r in report["streaming_tsbad_24_series"]["streams"]}
    # Fold complete assets before extracting any labeled training rows. First
    # two of every three hash-sorted, non-evaluation assets become training.
    ids = sorted(
        set(labels) - testids,
        key=lambda x: hashlib.sha256(("transfer-v1:" + x).encode()).digest(),
    )
    trainids = [s for i, s in enumerate(ids) if i % 3 != 2]
    valids = [s for i, s in enumerate(ids) if i % 3 == 2]
    train = [read_series(args.nab, k, labels[k]) for k in trainids]
    validation = [read_series(args.nab, k, labels[k]) for k in valids]
    model = fit_occupancy_model(train)
    alphas = (1.0, 0.25, 0.08, 0.025)

    def predict(row):
        base = model.predict_proba(row.pop("x"))[:, 1]
        smooth = [ewma(base, a) for a in alphas]
        if args.online_rank:
            smooth = [0.85 * prior_percentile(v) + 0.15 * v for v in smooth]
        row["scores"] = np.column_stack(smooth)
        return row

    for row in validation:
        predict(row)
    trials = []
    for idx in range(len(alphas)):
        pool = np.concatenate([r["scores"][:, idx] for r in validation])
        grid = np.unique(
            np.r_[
                np.quantile(pool, np.linspace(0.65, 1, 100)),
                np.nextafter(pool.max(), np.inf),
            ]
        )
        for threshold in grid:
            m = val_utility(validation, idx, float(threshold))
            if m["point_fpr"] <= (0.035 if args.online_rank else 0.05) and m[
                "false_alert_starts_per_day"
            ] <= (1.5 if args.online_rank else 2):
                trials.append((m["utility"], idx, float(threshold), m))
    _, index, threshold, validation_result = max(trials, key=lambda t: (t[0], t[2]))
    test = [predict(read_series(args.nab, k, labels[k])) for k in sorted(testids)]
    result = score(test, index, threshold)
    out = {
        "data_revision": revision,
        "population": "EXPOSED follow-up using identical 24 historical series. Prior streaming outcomes already known. No test series used for fitting, smoothing choice, or threshold.",
        "train_assets": trainids,
        "validation_assets": valids,
        "test_assets": sorted(testids),
        "training": "HistGradientBoosting on 19 prefix-only residual and persistence features across 23 development assets; no asset/domain ID, length, label-derived or timestamp-derived features",
        "selection": "11 disjoint validation assets; 4 EW smoothing factors and 100 score quantiles; maximize harmonic mean of point F1 and event-window recall subject to the stated validation budgets.",
        "online_rank": args.online_rank,
        "actual_validation_budgets": {
            "point_fpr": 0.035 if args.online_rank else 0.05,
            "false_alert_starts_per_day": 1.5 if args.online_rank else 2,
        },
        "calibration_note": "Rank variant blends 85% trailing 864-point within-asset score rank and 15% global probability; neither uses future values or outcomes.",
        "smoothing": alphas[index],
        "validation": validation_result,
        "candidate": result,
        "model_family": "experimental; not serving default",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }
    args.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")
    print({k: v for k, v in result.items() if k != "per_stream"})


if __name__ == "__main__":
    main()
