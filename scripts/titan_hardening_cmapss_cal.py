"""Hardened NASA C-MAPSS evaluation with strict train/calibration/test separation (P1).

Fixes the retrospective threshold limitation from Operation Titan Enterprise Ascension:
- Splits `train_FD00X.txt` into engine-disjoint `fit` (75% engines) and `cal` (25% engines).
- Selects operational alert thresholds strictly on healthy `cal` cycles (`RUL > 30`)
  at target FPRs (1%, 5%, 10%).
- Never touches `test_FD00X.txt` or `RUL_FD00X.txt` for scaling, feature weighting,
  model fitting, or threshold selection.
- Reports realized held-out FPR alongside precision, recall, PR-AUC, Brier, ECE,
  and median warning lead time for `baseline_regime_linear` vs
  `candidate_longitudinal_hgb` (and zero-shot cross-fault-mode transfers).
"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import average_precision_score, brier_score_loss

from scripts.titan_ascension_cmapss_eval import (
    HORIZON,
    _apply_regime_scaler,
    _causal_features,
    _ece,
    _fit_regime_scaler,
    _load_subset,
    _test_rul,
    _train_rul,
)


def _score_with_frozen_thresholds(
    y_te: np.ndarray,
    p_te: np.ndarray,
    units_te: np.ndarray,
    rul_te: np.ndarray,
    last_idx: np.ndarray,
    frozen_thresholds: dict[str, float],
) -> dict[str, Any]:
    y_snap = y_te[last_idx]
    p_snap = p_te[last_idx]
    neg_mask = y_te == 0
    pos_units = np.unique(units_te[last_idx][y_snap == 1])
    out: dict[str, Any] = {
        "cycle_pr_auc": round(float(average_precision_score(y_te, p_te)), 4),
        "cycle_brier": round(float(brier_score_loss(y_te, np.clip(p_te, 0.0, 1.0))), 4),
        "cycle_ece": round(_ece(y_te, p_te), 4),
        "snapshot_pr_auc": round(float(average_precision_score(y_snap, p_snap)), 4),
        "frozen_cal_operating_points": {},
    }
    for label, thr in frozen_thresholds.items():
        pred = p_te >= thr
        tp = int((pred & (y_te == 1)).sum())
        fp = int((pred & neg_mask).sum())
        fn = int((~pred & (y_te == 1)).sum())
        hits = 0
        leads = []
        for u in pos_units:
            hit_idx = np.flatnonzero((units_te == u) & (y_te == 1) & pred)
            if hit_idx.size:
                hits += 1
                leads.append(float(rul_te[hit_idx[0]]))
        pred_s = p_snap >= thr
        tp_s = int((pred_s & (y_snap == 1)).sum())
        out["frozen_cal_operating_points"][label] = {
            "threshold_from_cal": round(thr, 4),
            "realized_test_fpr": round(fp / max(1, int(neg_mask.sum())), 4),
            "cycle_recall": round(tp / max(1, tp + fn), 4),
            "cycle_precision": round(tp / max(1, tp + fp), 4),
            "snapshot_hits": tp_s,
            "snapshot_pos": int(y_snap.sum()),
            "engine_hits": hits,
            "engine_pos": int(len(pos_units)),
            "median_lead_cycles": round(float(np.median(leads)), 2) if leads else None,
        }
    return out


def _run_one(args: tuple[str, str, str, str, int]) -> tuple[str, str, dict[str, Any]]:
    section, name, tr_sub, te_sub, k_regimes = args
    t0 = time.perf_counter()
    root = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "cmapss" / "extracted"
    tr, _, _ = _load_subset(root, tr_sub)
    _, te, ru = _load_subset(root, te_sub)

    # Engine-disjoint fit (75%) vs calibration (25%) split strictly inside train_FD00X.
    rng = np.random.default_rng(20270101)
    tr_units = np.sort(np.unique(tr[:, 0].astype(np.int64)))
    perm = rng.permutation(tr_units)
    n_cal = max(15, int(round(0.25 * len(tr_units))))
    cal_units = set(int(u) for u in perm[:n_cal])
    cal_mask = np.isin(tr[:, 0].astype(np.int64), list(cal_units))
    fit_arr = tr[~cal_mask]
    cal_arr = tr[cal_mask]

    sc = _fit_regime_scaler(fit_arr, k_regimes)
    z_fit, _ = _apply_regime_scaler(fit_arr, sc)
    z_cal, _ = _apply_regime_scaler(cal_arr, sc)
    z_te, _ = _apply_regime_scaler(te, sc)
    f_fit = _causal_features(fit_arr, z_fit, sc)
    f_cal = _causal_features(cal_arr, z_cal, sc)
    f_te = _causal_features(te, z_te, sc)

    rul_fit = _train_rul(fit_arr)
    rul_cal = _train_rul(cal_arr)
    y_fit = (rul_fit <= HORIZON).astype(np.int64)
    y_cal = (rul_cal <= HORIZON).astype(np.int64)
    rul_te, last_idx = _test_rul(te, ru)
    y_te = (rul_te <= HORIZON).astype(np.int64)
    u_te = te[:, 0].astype(np.int64)

    # 1. Regime-normalized linear baseline
    ridge = Ridge(alpha=10.0).fit(f_fit["X_base"], np.log1p(np.minimum(rul_fit, 150.0)))
    lr_r = LogisticRegression(max_iter=500).fit(ridge.predict(f_fit["X_base"])[:, None], y_fit)
    p_cal_lin = lr_r.predict_proba(ridge.predict(f_cal["X_base"])[:, None])[:, 1]
    p_te_lin = lr_r.predict_proba(ridge.predict(f_te["X_base"])[:, None])[:, 1]

    # 2. Longitudinal HGB candidate (qualified winner from Ascension)
    hgb = HistGradientBoostingClassifier(
        max_iter=160, max_depth=5, learning_rate=0.06, l2_regularization=2.0, random_state=42
    ).fit(f_fit["X_long"], y_fit)
    p_cal_long = hgb.predict_proba(f_cal["X_long"])[:, 1]
    p_te_long = hgb.predict_proba(f_te["X_long"])[:, 1]

    targets = {"target_fpr_1pct": 0.01, "target_fpr_5pct": 0.05, "target_fpr_10pct": 0.10}
    thr_lin = {k: float(np.quantile(p_cal_lin[y_cal == 0], 1.0 - q)) for k, q in targets.items()}
    thr_long = {k: float(np.quantile(p_cal_long[y_cal == 0], 1.0 - q)) for k, q in targets.items()}

    return section, name, {
        "n_fit_engines": int(np.unique(fit_arr[:, 0]).size),
        "n_cal_engines": int(np.unique(cal_arr[:, 0]).size),
        "n_test_engines": int(len(last_idx)),
        "threshold_source": "DISJOINT_TRAIN_CALIBRATION_SPLIT_ZERO_TEST_PEEK",
        "runtime_s": round(time.perf_counter() - t0, 2),
        "baseline_regime_linear": _score_with_frozen_thresholds(y_te, p_te_lin, u_te, rul_te, last_idx, thr_lin),
        "candidate_longitudinal_hgb": _score_with_frozen_thresholds(y_te, p_te_long, u_te, rul_te, last_idx, thr_long),
    }


def main() -> None:
    jobs = [
        ("within_subset", "FD001", "FD001", "FD001", 1),
        ("within_subset", "FD002", "FD002", "FD002", 6),
        ("within_subset", "FD003", "FD003", "FD003", 1),
        ("within_subset", "FD004", "FD004", "FD004", 6),
        ("cross_fault_mode_transfer", "FD001_to_FD003", "FD001", "FD003", 1),
        ("cross_fault_mode_transfer", "FD002_to_FD004", "FD002", "FD004", 6),
    ]
    out: dict[str, Any] = {
        "dataset": "NASA C-MAPSS (Zenodo 15346912, CC-BY-4.0, simulated turbofan degradation)",
        "calibration_protocol": "Strict 75/25 engine-disjoint fit/cal split inside train; test untouched until final scoring.",
        "distinct_from_hdd_note": "NOT authentic Backblaze HDD failure prediction.",
        "within_subset": {},
        "cross_fault_mode_transfer": {},
    }
    with ProcessPoolExecutor(max_workers=6) as pool:
        for sec, name, res in pool.map(_run_one, jobs):
            out[sec][name] = res
            op1 = res["candidate_longitudinal_hgb"]["frozen_cal_operating_points"]["target_fpr_1pct"]
            op5 = res["candidate_longitudinal_hgb"]["frozen_cal_operating_points"]["target_fpr_5pct"]
            print(f"DONE {sec}/{name} ({res['runtime_s']}s) PR-AUC={res['candidate_longitudinal_hgb']['cycle_pr_auc']:.4f} | @cal1%: realFPR={op1['realized_test_fpr']:.4f} rec={op1['cycle_recall']:.4f} prec={op1['cycle_precision']:.4f} | @cal5%: realFPR={op5['realized_test_fpr']:.4f} rec={op5['cycle_recall']:.4f}", flush=True)
    dest = Path("docs/engineering/titan_enterprise_hardening/cmapss_cal_hardened.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest}")


if __name__ == "__main__":
    main()
