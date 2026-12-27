"""Two independent outputs: instantaneous anomaly classification and emitted alert starts.

This is a NEW interface/evaluation, not a reinterpretation of the prior one-state results.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.multiscale_stream import ewma, prior_percentile
from backend.evaluation.signal_regimes import joint_alert_state
from scripts.run_omega_xiii_nab import counts, frontier, score, source_revision
from scripts.run_omega_xiii_nab_transfer import fit_occupancy_model, read_series


def point_scores(occupancy):
    rank = prior_percentile(occupancy)
    return np.column_stack(
        (
            occupancy,
            rank,
            0.2 * occupancy + 0.8 * rank,
            np.sqrt(occupancy * rank),
            np.minimum(occupancy, rank),
        )
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("nab", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    revision = source_revision(a.nab)
    base = json.loads(
        (ROOT / "docs/engineering/TITAN_OMEGA_XIII_NAB_TRANSFER.json").read_text()
    )
    policy = json.loads(
        (
            ROOT / "docs/engineering/TITAN_OMEGA_XIII_NAB_INCIDENT_POLICY.json"
        ).read_text()
    )
    truth = json.loads((a.nab / "labels/combined_windows.json").read_text())
    train, valid, test = (
        base[k] for k in ("train_assets", "validation_assets", "test_assets")
    )
    if len(set(train) | set(valid) | set(test)) != 58 or (
        len(train),
        len(valid),
        len(test),
    ) != (23, 11, 24):
        raise ValueError("not the disjoint frozen asset population")
    model = fit_occupancy_model([read_series(a.nab, k, truth[k]) for k in train])

    def read(k):
        row = read_series(a.nab, k, truth[k])
        x = row.pop("x")
        raw = ewma(model.predict_proba(x)[:, 1], base["smoothing"])
        row["scores"] = point_scores(raw)
        return row

    val = [read(k) for k in valid]
    y = np.concatenate([r["truth"] for r in val])
    names = (
        "raw_probability",
        "prior_rank",
        "weighted_rank",
        "geometric_consensus",
        "minimum_consensus",
    )
    options = []
    for i, name in enumerate(names):
        s = np.concatenate([r["scores"][:, i] for r in val])
        th, tp, fp, tn, fn = frontier(y, s)
        f1 = 2 * tp / np.maximum(1, 2 * tp + fp + fn)
        ok = np.flatnonzero(fp <= 0.035 * (fp + tn))
        j = ok[np.argmax(f1[ok])]
        options.append(
            {
                "method": name,
                "index": i,
                "threshold": float(th[j]),
                "validation": counts(y, s >= th[j]),
            }
        )
    chosen = max(
        options,
        key=lambda q: (q["validation"]["f1"], q["validation"]["p"], -q["index"]),
    )
    rows = [read(k) for k in test]
    i = chosen["index"]
    t = chosen["threshold"]
    label = np.concatenate([r["truth"] for r in rows])
    pointscores = np.concatenate([r["scores"][:, i] for r in rows])
    pred = pointscores >= t
    old = policy["profiles"]["preserve_90pct"]
    hi = policy["basic_threshold"]
    for row in rows:
        row["page_state"] = joint_alert_state(
            row["scores"][:, 0],
            hi,
            policy["strong_threshold"],
            old["confirmations"],
            old["grace"],
        )
    joint = score(rows, 0, hi, "page_state")
    for k in (
        "tp",
        "fp",
        "tn",
        "fn",
        "event_windows_with_alert_start",
        "false_alert_starts",
    ):
        if joint[k] != old["candidate"][k]:
            raise ValueError("frozen paging policy did not reproduce")
    pagestate = np.concatenate([r["page_state"] for r in rows])
    out = {
        "source_revision": revision,
        "population": "Exposed original 24 NAB series. New explicitly separated interfaces; prior single-state results UNCHANGED. No deployment or blind validation.",
        "training": "Identical locked high-recall occupancy learner fitted on 23 development-only series. Optimize separate point head on 11 independent validation series, no evaluation labels.",
        "point_selector": "Pick highest validation unadjusted point F1 under <=3.5% pooled point FPR, then higher validation precision. Distinct raw, trailing-864 rank, linear blend, geometric consensus and minimum consensus scores; exact attainables, ties move together. No page release grace applied to individual classifications.",
        "point_validation_candidates": options,
        "selected_point_head": chosen["method"],
        "point_confusion": counts(label, pred),
        "point_pooled_ap": float(average_precision_score(label, pointscores)),
        "paging_head": {
            "description": "Frozen preserve_90pct two-channel policy; verified identical historical state confusion and starts before reporting. These metrics are emitted alert STARTS only.",
            **{
                k: joint[k]
                for k in (
                    "event_windows",
                    "event_windows_with_alert_start",
                    "false_alert_starts",
                    "observed_asset_days",
                    "false_alert_starts_per_asset_day",
                    "median_detection_latency_seconds",
                )
            },
        },
        "previous_uniform_alert_state": {
            k: joint[k] for k in ("tp", "fp", "tn", "fn", "p", "r", "f1", "fpr")
        },
        "head_disagreement": {
            "page_state_on_point_classification_off": int(
                np.count_nonzero(pagestate & ~pred)
            ),
            "point_classification_on_page_state_off": int(
                np.count_nonzero(~pagestate & pred)
            ),
        },
        "interpretation": "The point confusion is not the precision of notifications. The unchanged paging state has its own larger point FPR if interpreted as an anomaly class. Do not market the two heads as one improved classifier.",
        "qualification": "Exposure and repeated family design prohibit fresh claims. Independent external validation of each head and operator burden needed.",
        "promotion_eligible": False,
    }
    a.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")
    print(chosen["method"], out["point_confusion"], out["paging_head"], flush=True)


if __name__ == "__main__":
    main()
