"""Evaluate fragmentation reduction with a development-only, event-preservation constraint."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.multiscale_stream import ewma
from backend.evaluation.signal_regimes import joint_alert_state
from scripts.run_omega_xiii_nab import score, source_revision
from scripts.run_omega_xiii_nab_transfer import fit_occupancy_model, read_series
from scripts.run_omega_xiii_regime_transfer import metrics


def main():
    p = argparse.ArgumentParser()
    p.add_argument("nab", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    revision = source_revision(a.nab)
    frozen = json.loads(
        (ROOT / "docs/engineering/TITAN_OMEGA_XIII_NAB_TRANSFER.json").read_text()
    )
    labels = json.loads((a.nab / "labels/combined_windows.json").read_text())
    train, valid, test = (
        frozen[k] for k in ["train_assets", "validation_assets", "test_assets"]
    )
    if len(set(train) | set(valid) | set(test)) != 58 or not (
        len(train) == 23 and len(valid) == 11 and len(test) == 24
    ):
        raise ValueError("expected original asset-disjoint split")
    model = fit_occupancy_model([read_series(a.nab, k, labels[k]) for k in train])
    alpha = frozen["smoothing"]
    active = frozen["candidate"][
        "threshold"
    ]  # selected on 11 development assets, not on test

    def predict(k):
        row = read_series(a.nab, k, labels[k])
        row["scores"] = ewma(model.predict_proba(row.pop("x"))[:, 1], alpha)[:, None]
        return row

    val = [predict(k) for k in valid]
    reference = metrics(val, [r["scores"][:, 0] >= active for r in val])
    if abs(reference[0] - frozen["validation"]["point_f1"]) > 1e-9:
        raise ValueError("locked reference validation run differs")
    impulse = max(
        active,
        float(np.quantile(np.concatenate([r["scores"][:, 0] for r in val]), 0.995)),
    )
    # Set target sensitivity relative to preexisting development reference,
    # not relative to exposed accuracy. Find lowest false start rate under two
    # explicit recall-retention budgets while retaining >=95% of dev point F1.
    budgets = {"preserve_all_events": 1.0, "preserve_90pct": 0.9}
    options = {}
    candidates = []
    for n in (1, 2, 3, 4):
        for grace in (0, 1, 2, 4, 8, 16):
            v = metrics(
                val,
                [
                    joint_alert_state(r["scores"][:, 0], active, impulse, n, grace)
                    for r in val
                ],
            )
            f1, recall, fpr, rate = v
            candidates.append({"confirmations": n, "grace": grace, "metrics": v})
            for key, retain in budgets.items():
                if (
                    f1 >= 0.95 * reference[0]
                    and recall >= retain * reference[1]
                    and fpr <= 1.5 * reference[2]
                ):
                    rank = (-rate, f1, -grace, -n)
                    if key not in options or rank > options[key][0]:
                        options[key] = (rank, n, grace, v)
    if options.keys() != budgets.keys():
        raise ValueError("unreachable reference policy")
    rows = [predict(k) for k in test]
    out = {
        "population": "Same exposed historical 24 assets. Previous results informed policy family, never operating point. No unseen claim.",
        "data_revision": revision,
        "reference_model": "Same locked high-recall occupancy detector as NAB_TRANSFER. Ability to reproduce its validation F1 required before evaluation.",
        "basic_threshold": active,
        "strong_impulse_quantile": 0.995,
        "strong_threshold": impulse,
        "rearm": "Hard impulses trigger immediately; regular alerts require n consecutive high occupancy samples. Fixed finite positive release grace coalesces fragments and counts into point FPR.",
        "metrics_order": [
            "point_f1",
            "event_window_recall",
            "point_fpr",
            "false_starts_per_asset_day",
        ],
        "reference_validation": reference,
        "all_validation_trials": candidates,
        "selection": "Minimum validation false-start rate with each requested recall retention, >=95% original F1, <=1.5x original point FPR; no eval-based choice between profiles.",
        "profiles": {},
        "promotion_eligible": False,
    }
    for key, (_, n, g, v) in options.items():
        for row in rows:
            row["decisions"] = joint_alert_state(
                row["scores"][:, 0], active, impulse, n, g
            )
        res = score(rows, 0, active, "decisions")
        out["profiles"][key] = {
            "confirmations": n,
            "grace": g,
            "validation": v,
            "candidate": res,
        }
        print(
            key,
            n,
            g,
            {
                k: res[k]
                for k in [
                    "p",
                    "r",
                    "f1",
                    "fpr",
                    "event_windows_with_alert_start",
                    "false_alert_starts",
                    "median_detection_latency_seconds",
                ]
            },
            flush=True,
        )
    a.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
