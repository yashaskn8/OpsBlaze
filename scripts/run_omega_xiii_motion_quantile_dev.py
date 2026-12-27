"""Prespecified normal-only conditional upper-tail forecast; DEV only.

Reuse the previous frozen ablation's identical incumbent folds. No original
validation or historical/external evaluation asset is loaded or fit.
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
from backend.evaluation.normal_motion_quantile import (
    exceedance_score,
    fit_normal_motion_quantile,
    motion_features,
)
from scripts.run_omega_xiii_nab import counts, source_revision
from scripts.run_omega_xiii_nab_transfer import read_series
from scripts.run_omega_xiii_recurrence_dev import aggregate, choose_threshold, dev_folds

RECURRENCE_RECEIPT_HASH = (
    "59fa192529ce0c8af93b13c3edcb90a10ba4518f6cbdbd8fc9cc8ca38b859f6c"
)


def assess(rows: dict, scores: dict, assets: list[str], threshold: float) -> dict:
    y = np.concatenate([rows[a]["truth"] for a in assets])
    s = np.concatenate([scores[a] for a in assets])
    hit = total = false_starts = 0
    days = 0.0
    for a in assets:
        row = rows[a]
        p = scores[a] >= threshold
        on = np.flatnonzero(p & ~np.r_[False, p[:-1]])
        false_starts += int(np.count_nonzero(row["truth"][on] == 0))
        for lo, hi in row["windows"]:
            i = on.searchsorted(lo)
            hit += int(i < len(on) and on[i] <= hi)
        total += len(row["windows"])
        days += (row["times"][-1] - row["times"][0]) / 86400
    return {
        **counts(y, s >= threshold),
        "average_precision": float(average_precision_score(y, s)),
        "event_hits": hit,
        "event_windows": total,
        "false_alert_starts": false_starts,
        "asset_days": days,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("nab", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    revision = source_revision(args.nab)
    old_file = ROOT / "docs/engineering/TITAN_OMEGA_XIII_NAB_RECURRENCE_DEV.json"
    raw = old_file.read_bytes()
    if hashlib.sha256(raw).hexdigest() != RECURRENCE_RECEIPT_HASH:
        raise ValueError("previous frozen DEV receipt changed")
    old = json.loads(raw)
    transfer = json.loads(
        (ROOT / "docs/engineering/TITAN_OMEGA_XIII_NAB_TRANSFER.json").read_text()
    )
    train, valid, test = (
        set(transfer[k]) for k in ("train_assets", "validation_assets", "test_assets")
    )
    if (len(train), len(valid), len(test), len(train | valid | test)) != (
        23,
        11,
        24,
        58,
    ):
        raise ValueError("unexpected historical asset identities")
    splits = dev_folds(sorted(train))
    if (
        splits != [f["split"] for f in old["folds"]]
        or old["source_revision"] != revision
    ):
        raise ValueError("incompatible paired DEV split")
    labels = json.loads((args.nab / "labels/combined_windows.json").read_text())
    rows = {
        a: read_series(args.nab, a, labels[a], feature_fn=motion_features)
        for a in sorted(train)
    }
    del labels
    receipts = []
    for split, prior in zip(splits, old["folds"], strict=True):
        fitted = fit_normal_motion_quantile(
            [(rows[a]["x"], rows[a]["truth"]) for a in split["train"]]
        )
        scores = {
            a: exceedance_score(fitted, rows[a]["x"])
            for a in split["calibration"] + split["assessment"]
        }
        threshold, calibration = choose_threshold(rows, scores, split["calibration"])
        result = assess(rows, scores, split["assessment"], threshold)
        baseline = prior["models"]["incumbent_representation"]
        b = baseline["assessment"]
        if (
            result["tp"] + result["fn"],
            result["fp"] + result["tn"],
            result["event_windows"],
            result["asset_days"],
        ) != (
            b["tp"] + b["fn"],
            b["fp"] + b["tn"],
            b["event_windows"],
            b["asset_days"],
        ):
            raise ValueError("paired assessment populations differ")
        receipts.append(
            {
                "domain": prior["domain"],
                "split": split,
                "incumbent": baseline,
                "candidate": {
                    "threshold": threshold,
                    "calibration": calibration,
                    "assessment": result,
                },
            }
        )
        print(
            prior["domain"],
            {
                k: result[k]
                for k in ("tp", "fp", "tn", "fn", "event_hits", "false_alert_starts")
            },
            flush=True,
        )
    b, c = (
        aggregate([r[name]["assessment"] for r in receipts])
        for name in ("incumbent", "candidate")
    )
    if b != old["aggregate"]["incumbent_representation"]:
        raise ValueError("baseline aggregate identity mismatch")
    per_domain_fp_nonincrease = all(
        r["candidate"]["assessment"]["fp"] <= r["incumbent"]["assessment"]["fp"]
        for r in receipts
    )
    passes = (
        c["f1"] > b["f1"]
        and c["fp"] < b["fp"]
        and c["tp"] >= b["tp"]
        and c["event_hits"] >= b["event_hits"]
        and c["false_alert_starts"] <= b["false_alert_starts"]
        and per_domain_fp_nonincrease
    )
    report = {
        "source_revision": revision,
        "baseline_receipt_sha256": RECURRENCE_RECEIPT_HASH,
        "population": "Identical exposed 23 DEV assets and prior 4 leave-domain-out folds. The earlier recurrence ablation is closed. This alternative is subsequent development only, with previous fold outcomes known, not independent validation.",
        "original_validation_assets_used": 0,
        "original_eval_assets_used": 0,
        "method": "Forecast 95th conditional quantile of max log normalized innovation using explicitly normal-only targets, equal fit-asset weights, 10 completed-motion context features, fixed quantile gradient boosting learner. Causal exceedance of learned upper quantile, smoothed by EWMA .25. Same 3.5%-budget point F1 calibration and disjoint assessment populations as earlier incumbent; no additional search.",
        "prespecified_gate": "Strict higher aggregate point F1, strictly lower FP, no TP loss, no event-hit loss, no false-start increase, and no FP increase in ANY held domain. A pass would support further independent validation only, not promotion or statistical significance.",
        "incumbent": b,
        "candidate": c,
        "folds": receipts,
        "per_domain_fp_nonincrease": per_domain_fp_nonincrease,
        "development_gate_pass": passes,
        "promotion_eligible": False,
        "limitations": [
            "Event-window labels do not provide exact pointwise fault boundaries; no point-adjustment applied.",
            "Quantile estimates need not retain their nominal coverage under dependent or shifted telemetry.",
            "Four development domains are insufficient for a reliable inference of broad transfer. No original heldout or external rerun and no adaptation after this result.",
        ],
    }
    args.out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print({"incumbent": b, "candidate": c, "gate": passes}, flush=True)


if __name__ == "__main__":
    main()
