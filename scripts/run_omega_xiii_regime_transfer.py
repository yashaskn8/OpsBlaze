"""Compare two predeclared online-alert budgets with strictly disjoint fitting assets."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.multiscale_stream import ewma, prior_percentile
from backend.evaluation.signal_regimes import hysteresis, regime_features
from scripts.run_omega_xiii_nab import score, source_revision
from scripts.run_omega_xiii_nab_transfer import read_series


def metrics(rows, predictions):
    tp = fp = tn = fn = hits = windows = starts = 0
    days = 0.0
    for row, p in zip(rows, predictions, strict=True):
        y = row["truth"]
        tp += np.count_nonzero(p & (y == 1))
        fp += np.count_nonzero(p & (y == 0))
        fn += np.count_nonzero(~p & (y == 1))
        tn += np.count_nonzero(~p & (y == 0))
        on = np.flatnonzero(p & ~np.r_[False, p[:-1]])
        starts += np.count_nonzero(y[on] == 0)
        for a, b in row["windows"]:
            j = on.searchsorted(a)
            hits += int(j < len(on) and on[j] <= b)
        windows += len(row["windows"])
        days += (row["times"][-1] - row["times"][0]) / 86400
    return (
        2 * tp / max(1, 2 * tp + fp + fn),
        hits / max(1, windows),
        fp / max(1, fp + tn),
        starts / max(1e-9, days),
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("nab", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    revision = source_revision(a.nab)
    windows = json.loads((a.nab / "labels/combined_windows.json").read_text())
    prev = json.loads(
        (ROOT / "docs/engineering/TITAN_OMEGA_XII_NAB_RECALL_RECOVERY.json").read_text()
    )
    testids = sorted(
        r["series_id"] for r in prev["streaming_tsbad_24_series"]["streams"]
    )
    ids = sorted(
        set(windows) - set(testids),
        key=lambda s: hashlib.sha256(("transfer-v1:" + s).encode()).digest(),
    )
    trainids = [k for i, k in enumerate(ids) if i % 3 != 2]
    valids = [k for i, k in enumerate(ids) if i % 3 == 2]

    def read(k):
        return read_series(a.nab, k, windows[k], feature_fn=regime_features)

    train = [read(k) for k in trainids]
    y = np.concatenate([r["truth"] for r in train])
    # Equal asset influence up to square-root length, rather than allowing the
    # longest asset to determine the classifier; then balance two training classes.
    w = np.concatenate(
        [np.full(len(r["truth"]), 1 / np.sqrt(len(r["truth"]))) for r in train]
    )
    for target in (0, 1):
        w[y == target] *= len(y) / 2 / w[y == target].sum()
    model = HistGradientBoostingClassifier(
        max_iter=70,
        max_leaf_nodes=14,
        min_samples_leaf=80,
        l2_regularization=2,
        learning_rate=0.07,
        random_state=42,
        early_stopping=False,
    )
    model.fit(np.concatenate([r["x"] for r in train]), y, sample_weight=w)
    del train

    def predict(k):
        row = read(k)
        raw = model.predict_proba(row.pop("x"))[:, 1]
        s = ewma(raw, 0.20)
        row["scores"] = (0.8 * prior_percentile(s) + 0.2 * s)[:, None]
        return row

    val = [predict(k) for k in valids]
    pooled = np.concatenate([r["scores"][:, 0] for r in val])
    thresholds = np.unique(np.r_[np.quantile(pooled, np.linspace(0.82, 1, 52)), 1.001])
    budgets = {"low_page": (0.035, 1.2), "high_recall": (0.08, 1.8)}
    choices = {}
    trials = 0
    for h in thresholds:
        for gap in (0.06, 0.14):
            for n in (1, 2):
                trial = metrics(
                    val, [hysteresis(r["scores"][:, 0], h, gap, n) for r in val]
                )
                f1, recall, fpr, rate = trial
                trials += 1
                utility = 2 * f1 * recall / max(1e-12, f1 + recall)
                for key, (max_fpr, max_rate) in budgets.items():
                    if fpr <= max_fpr and rate <= max_rate:
                        ordering = (utility, -rate, h)
                        if key not in choices or ordering > choices[key][0]:
                            choices[key] = (ordering, float(h), gap, n, trial)
    if choices.keys() != budgets.keys():
        raise ValueError("no valid dev operating point")
    test = [predict(k) for k in testids]
    out = {
        "data_revision": revision,
        "cohort": "EXPOSED identical 24 prior XII assets; no test stream used for fitting, threshold or choosing between the two profiles.",
        "method": "Cadence-aware hourly/daily/weekly lag residuals with staleness/missingness gates, volatility and persistent changes, trained HGB with per-asset and class weights, prior within-asset rank, sequential causal hysteresis. Decisions never backdated; AP uses underlying score, not binary decision.",
        "split": {"train": trainids, "validation": valids, "evaluation": testids},
        "predeclared_budgets": budgets,
        "selection": "On the 11 validation assets maximize harmonic mean of point F1 and event-window recall subject to point FPR/false start per asset-day budgets; breaks ties toward fewer false starts then higher threshold.",
        "calibration_trials": trials,
        "profiles": {},
        "production_promotion": False,
        "unseen_generalization_measured": False,
    }
    for key, (_, h, gap, n, validation) in choices.items():
        for row in test:
            row["decisions"] = hysteresis(row["scores"][:, 0], h, gap, n)
        res = score(test, 0, h, "decisions")
        out["profiles"][key] = {
            "threshold": h,
            "release_gap": gap,
            "confirmations": n,
            "validation": dict(
                zip(
                    (
                        "point_f1",
                        "event_recall",
                        "point_fpr",
                        "false_starts_per_asset_day",
                    ),
                    validation,
                    strict=True,
                )
            ),
            "candidate": res,
        }
        print(
            key,
            {
                k: res[k]
                for k in (
                    "f1",
                    "p",
                    "r",
                    "fpr",
                    "event_windows_with_alert_start",
                    "false_alert_starts",
                    "median_detection_latency_seconds",
                )
            },
            flush=True,
        )
    a.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
