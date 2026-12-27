"""One frozen, development-only, leave-domain-out recurrence ablation.

No original XII evaluation asset and no earlier validation asset participates.
Each domain is assessed exactly once under a model fitted and calibrated on
other DEV domains. This is exploratory cross-validation, not blind evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.causal_recurrence import augmented_recurrence_features
from backend.evaluation.multiscale_stream import ewma
from scripts.run_omega_xiii_nab import counts, frontier, source_revision
from scripts.run_omega_xiii_nab_transfer import fit_occupancy_model, read_series

CALIBRATION_FPR = 0.035
FEATURE_COUNT_BASELINE = 19
SALT = "omega-xiii-analog-dev-v1:"


def domain(asset: str) -> str:
    group = asset.split("/", 1)[0]
    return "artificial" if group.startswith("artificial") else group


def dev_folds(development_assets: list[str]) -> list[dict[str, list[str]]]:
    """Four disjoint held domains; group-preserving calibration sampling."""
    if len(set(development_assets)) != len(development_assets):
        raise ValueError("duplicate DEV asset")
    groups = sorted({domain(a) for a in development_assets})
    if len(groups) < 3:
        raise ValueError("at least three domains are required")
    by_group = {
        g: sorted(
            [a for a in development_assets if domain(a) == g],
            key=lambda a: hashlib.sha256((SALT + a).encode()).digest(),
        )
        for g in groups
    }
    if min(map(len, by_group.values())) < 3:
        raise ValueError("each DEV domain needs at least three assets")
    folds = []
    for withheld in groups:
        fit, calibration = [], []
        for group in groups:
            if group == withheld:
                continue
            sources = by_group[group]
            n = max(1, len(sources) // 3)
            calibration.extend(sources[:n])
            fit.extend(sources[n:])
        folds.append(
            {"train": fit, "calibration": calibration, "assessment": by_group[withheld]}
        )
    return folds


def fit_predict(rows: dict, split: dict, features: int) -> dict:
    # Equal learner, smoothing, threshold selection, and source rows. Only the
    # additional prefix-only recurrence features differ between models.
    train = [{**rows[a], "x": rows[a]["x"][:, :features]} for a in split["train"]]
    model = fit_occupancy_model(train)
    output = {}
    for name in split["calibration"] + split["assessment"]:
        output[name] = ewma(
            model.predict_proba(rows[name]["x"][:, :features])[:, 1], 0.25
        )
    return output


def choose_threshold(rows: dict, scores: dict, assets: list[str]) -> tuple[float, dict]:
    labels = np.concatenate([rows[a]["truth"] for a in assets])
    values = np.concatenate([scores[a] for a in assets])
    if not 0 < labels.sum() < len(labels):
        raise ValueError("calibration fold must contain both classes")
    th, tp, fp, tn, fn = frontier(labels, values)
    f1 = 2 * tp / np.maximum(1, 2 * tp + fp + fn)
    allowed = np.flatnonzero(fp <= CALIBRATION_FPR * (fp + tn))
    best = allowed[np.argmax(f1[allowed])]
    threshold = float(th[best])
    return threshold, counts(labels, values >= threshold)


def assess(rows: dict, scores: dict, assets: list[str], threshold: float) -> dict:
    ys = np.concatenate([rows[a]["truth"] for a in assets])
    ss = np.concatenate([scores[a] for a in assets])
    result = counts(ys, ss >= threshold)
    hit, windows, false_pages, days = 0, 0, 0, 0.0
    diagnose = {
        "well_supported_recurrence": {
            "normal_fp": 0,
            "positive_fn": 0,
            "normal": 0,
            "positive": 0,
        },
        "other": {"normal_fp": 0, "positive_fn": 0, "normal": 0, "positive": 0},
    }
    for a in assets:
        row = rows[a]
        y = row["truth"]
        p = scores[a] >= threshold
        on = np.flatnonzero(p & ~np.r_[False, p[:-1]])
        false_pages += int(np.count_nonzero(y[on] == 0))
        days += (row["times"][-1] - row["times"][0]) / 86400
        for lo, hi in row["windows"]:
            j = on.searchsorted(lo)
            hit += int(j < len(on) and on[j] <= hi)
        windows += len(row["windows"])
        x = row["x"]
        # Prespecified descriptive partition, never used in selection.
        supported = (x[:, 19] == 1) & (x[:, 20] <= 0.5) & (x[:, 22] <= 1.0)
        for name, mask in (
            ("well_supported_recurrence", supported),
            ("other", ~supported),
        ):
            diag = diagnose[name]
            diag["normal_fp"] += int(np.count_nonzero(mask & p & (y == 0)))
            diag["positive_fn"] += int(np.count_nonzero(mask & ~p & (y == 1)))
            diag["normal"] += int(np.count_nonzero(mask & (y == 0)))
            diag["positive"] += int(np.count_nonzero(mask & (y == 1)))
    return {
        **result,
        "average_precision": float(average_precision_score(ys, ss)),
        "event_hits": hit,
        "event_windows": windows,
        "false_alert_starts": false_pages,
        "asset_days": days,
        "recurrence_diagnostic": diagnose,
    }


def aggregate(results: list[dict]) -> dict:
    tp, fp, tn, fn = (sum(r[k] for r in results) for k in ("tp", "fp", "tn", "fn"))
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "p": tp / max(1, tp + fp),
        "r": tp / max(1, tp + fn),
        "f1": 2 * tp / max(1, 2 * tp + fp + fn),
        "fpr": fp / max(1, fp + tn),
        "event_hits": sum(r["event_hits"] for r in results),
        "event_windows": sum(r["event_windows"] for r in results),
        "false_alert_starts": sum(r["false_alert_starts"] for r in results),
        "mean_domain_average_precision": float(
            np.mean([r["average_precision"] for r in results])
        ),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("nab", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    revision = source_revision(args.nab)
    prior = json.loads(
        (ROOT / "docs/engineering/TITAN_OMEGA_XIII_NAB_TRANSFER.json").read_text()
    )
    dev, validation, test = (
        set(prior[k]) for k in ("train_assets", "validation_assets", "test_assets")
    )
    if (len(dev), len(validation), len(test), len(dev | validation | test)) != (
        23,
        11,
        24,
        58,
    ):
        raise ValueError("historical asset identity changed")
    labels = json.loads((args.nab / "labels/combined_windows.json").read_text())
    # Only DEV asset data files and their windows are read by feature/label
    # generation; no evaluation or prior validation asset is extracted.
    rows = {
        a: read_series(args.nab, a, labels[a], feature_fn=augmented_recurrence_features)
        for a in sorted(dev)
    }
    del labels
    folds = dev_folds(sorted(dev))
    receipts = []
    for split in folds:
        record = {
            "split": split,
            "domain": domain(split["assessment"][0]),
            "models": {},
        }
        for name, k in (
            ("incumbent_representation", FEATURE_COUNT_BASELINE),
            ("augmented_recurrence", rows[split["train"][0]]["x"].shape[1]),
        ):
            scores = fit_predict(rows, split, k)
            threshold, calibration = choose_threshold(
                rows, scores, split["calibration"]
            )
            result = assess(rows, scores, split["assessment"], threshold)
            record["models"][name] = {
                "threshold": threshold,
                "calibration": calibration,
                "assessment": result,
            }
            print(
                record["domain"],
                name,
                {
                    k: result[k]
                    for k in (
                        "tp",
                        "fp",
                        "tn",
                        "fn",
                        "event_hits",
                        "false_alert_starts",
                    )
                },
                flush=True,
            )
        receipts.append(record)
    aggregate_metrics = {
        name: aggregate([r["models"][name]["assessment"] for r in receipts])
        for name in ("incumbent_representation", "augmented_recurrence")
    }
    b, c = (
        aggregate_metrics[k]
        for k in ("incumbent_representation", "augmented_recurrence")
    )
    passing = (
        c["f1"] > b["f1"]
        and c["fp"] < b["fp"]
        and c["tp"] >= b["tp"]
        and c["event_hits"] >= b["event_hits"]
        and c["false_alert_starts"] <= b["false_alert_starts"]
    )
    report = {
        "source_revision": revision,
        "population": "ONLY the original 23 DEV assets (all previously used to fit various methods). Fourfold grouped leave-one-domain-out cross-validation; each assessment domain is absent from that fold's fit AND calibration. Not a fresh or blind evaluation.",
        "original_validation_assets_used": 0,
        "original_evaluation_assets_used": 0,
        "fit_policy": "Exact same shared HGB occupancy fitting routine per fold for both arms; 0.25 causal EWMA; exact attainable calibration point F1 maximum at <=3.5% point FPR. No model-family or parameter search. Assessment disclosed once.",
        "prespecified_gate": "Require strictly higher aggregate point F1, strictly fewer normal FP, no TP loss, no event-hit loss, and no increase in false starts before proposing any further external evaluation.",
        "representation": "19 previous features vs 19 plus 9 bounded historical-analog context and next-difference features. Analog chosen without seeing query's next value; no timestamps, asset IDs or domain IDs in classifier features.",
        "folds": receipts,
        "aggregate": aggregate_metrics,
        "dev_gate_pass": passing,
        "production_promotion": False,
        "limitations": [
            "Prior development data is already exposed. Leave-domain-out grouping tests only within these four DEV domains.",
            "Per-fold assessment thresholds differ; aggregate counts sum disjoint complete assets. Mean AP is macro by domain.",
            "No retuning on assessment outcomes, no claim of repairing the separate historical or external cohorts.",
        ],
    }
    args.out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(aggregate_metrics, "DEV gate", passing, flush=True)


if __name__ == "__main__":
    main()
