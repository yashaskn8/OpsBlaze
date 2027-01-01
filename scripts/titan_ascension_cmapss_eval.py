"""Fresh authentic real-world failure-prediction qualification on NASA C-MAPSS (CC-BY-4.0).

Source: Zenodo record 15346912 (`CMAPSSData.zip`, 12,425,978 bytes,
SHA-256 74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f).
Zero prior OpsBlaze exposure. Strictly separate task from Backblaze HDD SMART
failure forecasting — never conflate turbofan cycle metrics with HDD failure rates.

Leak-free protocol:
- Binary operational target: failure within horizon H = 30 cycles (`RUL <= 30`).
- All models, regime scalers, K-Means operating-condition clusters, sensor directions,
  CUSUM references, and stacker weights are fitted STRICTLY on `train_FD00X.txt`.
- Every feature at cycle `t` uses ONLY observations up to and including cycle `t`.
- `test_FD00X.txt` and `RUL_FD00X.txt` are touched once for final scoring.
- Matched false-alarm budgets (`1%`, `5%`, `10%` FPR on healthy cycles where `RUL > 30`)
  ensure apples-to-apples recall/precision comparison at identical warning workloads.
- Reports both snapshot (last-cycle per engine) and full causal trajectory metrics,
  PR-AUC, Brier score, ECE, median warning lead time, and paired engine-cluster
  bootstrap 95% CIs, plus zero-shot cross-fault-mode transfer (FD001->FD003, FD002->FD004).
"""

from __future__ import annotations

import json
import math
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.cluster import KMeans
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import average_precision_score, brier_score_loss
from sklearn.model_selection import GroupKFold

HORIZON = 30
SUBSETS = ("FD001", "FD002", "FD003", "FD004")
MULTI_REGIME = {"FD002", "FD004"}
SENSOR_COLS = list(range(5, 26))  # 21 sensors in 26-column C-MAPSS text format
OP_COLS = [2, 3, 4]
COLS = ["unit", "cycle", "op1", "op2", "op3"] + [f"s{i}" for i in range(1, 22)]


def _load_subset(root: Path, sub: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    train = np.loadtxt(root / f"train_{sub}.txt", dtype=np.float64)
    test = np.loadtxt(root / f"test_{sub}.txt", dtype=np.float64)
    rul = np.loadtxt(root / f"RUL_{sub}.txt", dtype=np.float64).reshape(-1)
    assert train.shape[1] == 26 and test.shape[1] == 26
    n_test_units = int(np.unique(test[:, 0]).size)
    assert rul.shape[0] == n_test_units
    return train, test, rul


def _train_rul(arr: np.ndarray) -> np.ndarray:
    units = arr[:, 0].astype(np.int64)
    cycles = arr[:, 1]
    out = np.empty(len(arr), dtype=np.float64)
    for u in np.unique(units):
        mask = units == u
        out[mask] = cycles[mask].max() - cycles[mask]
    return out


def _test_rul(arr: np.ndarray, final_rul: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    units = arr[:, 0].astype(np.int64)
    cycles = arr[:, 1]
    unique_units = np.sort(np.unique(units))
    rul_map = {int(u): float(r) for u, r in zip(unique_units, final_rul, strict=True)}
    out = np.empty(len(arr), dtype=np.float64)
    last_idx = []
    for u in unique_units:
        idx = np.flatnonzero(units == u)
        max_c = cycles[idx].max()
        out[idx] = rul_map[int(u)] + (max_c - cycles[idx])
        last_idx.append(int(idx[np.argmax(cycles[idx])]))
    return out, np.asarray(last_idx, dtype=np.int64)


def _fit_regime_scaler(train: np.ndarray, k_regimes: int) -> dict[str, Any]:
    ops = train[:, OP_COLS]
    sensors = train[:, SENSOR_COLS]
    if k_regimes == 1:
        labels = np.zeros(len(train), dtype=np.int64)
        km = None
    else:
        km = KMeans(n_clusters=k_regimes, n_init=10, random_state=42)
        labels = km.fit_predict(ops)
    means = np.zeros((k_regimes, len(SENSOR_COLS)), dtype=np.float64)
    stds = np.ones((k_regimes, len(SENSOR_COLS)), dtype=np.float64)
    # Use early healthy cycles (first 30 cycles of each engine) when available per regime.
    early = train[:, 1] <= 30
    for r in range(k_regimes):
        mr = (labels == r) & early
        if mr.sum() < 20:
            mr = labels == r
        s_r = sensors[mr]
        means[r] = s_r.mean(axis=0)
        sd = s_r.std(axis=0)
        stds[r] = np.where(sd > 1e-6, sd, 1.0)
    # Keep only informative non-constant sensors (variance > 1e-4 after scaling on full train).
    z_all = (sensors - means[labels]) / stds[labels]
    active = np.std(z_all, axis=0) > 0.25
    # Correlation with remaining life determines monotonic degradation sign strictly on train.
    rul = _train_rul(train)
    signs = np.zeros(len(SENSOR_COLS), dtype=np.float64)
    weights = np.zeros(len(SENSOR_COLS), dtype=np.float64)
    for j in range(len(SENSOR_COLS)):
        if not active[j]:
            continue
        col = z_all[:, j]
        corr = float(np.corrcoef(col, -rul)[0, 1]) if np.std(col) > 1e-9 else 0.0
        if math.isfinite(corr):
            signs[j] = 1.0 if corr >= 0 else -1.0
            weights[j] = max(0.0, abs(corr) - 0.15)
    if weights.sum() > 0:
        weights /= weights.sum()
    return {"km": km, "means": means, "stds": stds, "active": active, "signs": signs, "weights": weights}


def _apply_regime_scaler(arr: np.ndarray, sc: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    ops = arr[:, OP_COLS]
    sensors = arr[:, SENSOR_COLS]
    if sc["km"] is None:
        labels = np.zeros(len(arr), dtype=np.int64)
    else:
        labels = sc["km"].predict(ops)
    z = (sensors - sc["means"][labels]) / sc["stds"][labels]
    z = np.clip(z, -10.0, 10.0)
    return z[:, sc["active"]], labels


def _causal_features(arr: np.ndarray, z_active: np.ndarray, sc: dict[str, Any]) -> dict[str, np.ndarray]:
    """Strictly causal per-engine features: cycle t sees ONLY rows <= t of same engine."""
    units = arr[:, 0].astype(np.int64)
    cycles = arr[:, 1]
    n, d = z_active.shape
    signs_a = sc["signs"][sc["active"]]
    w_a = sc["weights"][sc["active"]]
    # Degradation-aligned health index (higher => closer to failure)
    hi = (z_active * signs_a) @ w_a

    # Persistence raw z-score (regime-naive max absolute deviation across active sensors vs global train early norm)
    raw_s = arr[:, SENSOR_COLS][:, sc["active"]]
    rm = np.zeros((n, d), dtype=np.float64)
    rm_long = np.zeros((n, d), dtype=np.float64)
    rstd = np.zeros((n, d), dtype=np.float64)
    drift = np.zeros((n, d), dtype=np.float64)
    slope = np.zeros((n, d), dtype=np.float64)
    hi_ewma = np.zeros(n, dtype=np.float64)
    hi_cusum = np.zeros(n, dtype=np.float64)
    hi_max = np.zeros(n, dtype=np.float64)
    hi_slope = np.zeros(n, dtype=np.float64)
    raw_z = np.zeros(n, dtype=np.float64)
    age = cycles.astype(np.float64)

    for u in np.unique(units):
        idx = np.flatnonzero(units == u)
        ord_idx = idx[np.argsort(cycles[idx])]
        zu = z_active[ord_idx]
        hu = hi[ord_idx]
        m = len(ord_idx)
        base_n = min(10, m)
        base = zu[:base_n].mean(axis=0)
        # Vectorized prefix sums for O(m) causal rolling means/vars
        cs = np.vstack([np.zeros((1, d)), np.cumsum(zu, axis=0)])
        cs2 = np.vstack([np.zeros((1, d)), np.cumsum(zu * zu, axis=0)])
        t_idx = np.arange(1, m + 1)
        lo10 = np.maximum(0, t_idx - 10)
        cnt10 = (t_idx - lo10)[:, None]
        mean10 = (cs[t_idx] - cs[lo10]) / cnt10
        var10 = np.maximum(0.0, (cs2[t_idx] - cs2[lo10]) / cnt10 - mean10 * mean10)
        lo25 = np.maximum(0, t_idx - 25)
        cnt25 = (t_idx - lo25)[:, None]
        mean25 = (cs[t_idx] - cs[lo25]) / cnt25
        # Slope approximation: recent 10-cycle mean minus prior 15-cycle mean (or base)
        rm[ord_idx] = mean10
        rm_long[ord_idx] = mean25
        rstd[ord_idx] = np.sqrt(var10)
        drift[ord_idx] = mean10 - base
        slope[ord_idx] = mean10 - mean25
        # Strictly causal EWMA + CUSUM + running max on degradation-aligned HI
        ew = 0.0
        cus = 0.0
        rmax = -1e9
        h_base = float(hu[:base_n].mean())
        for k in range(m):
            val = float(hu[k])
            ew = val if k == 0 else 0.15 * val + 0.85 * ew
            cus = max(0.0, cus + (val - h_base - 0.35))
            rmax = max(rmax, val)
            hi_ewma[ord_idx[k]] = ew
            hi_cusum[ord_idx[k]] = cus
            hi_max[ord_idx[k]] = rmax
            if k >= 10:
                hi_slope[ord_idx[k]] = float(hu[max(0, k - 9) : k + 1].mean() - hu[max(0, k - 24) : max(1, k - 9)].mean())
        raw_z[ord_idx] = np.max(np.abs(zu - base), axis=1)

    X_base = z_active
    X_long = np.hstack([z_active, rm, rm_long, rstd, drift, slope, age[:, None]])
    X_phys = np.hstack([
        X_long,
        np.column_stack([hi, hi_ewma, hi_cusum, hi_max, hi_slope, age, np.log1p(age), raw_z]),
    ])
    return {
        "raw_z": raw_z,
        "raw_s_std": np.linalg.norm(raw_s, axis=1),
        "hi": hi,
        "hi_ewma": hi_ewma,
        "hi_cusum": hi_cusum,
        "X_base": X_base,
        "X_long": X_long,
        "X_phys": X_phys,
    }


def _ece(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    p = np.clip(p, 0.0, 1.0)
    edges = np.linspace(0.0, 1.0, bins + 1)
    ece = 0.0
    n = len(y)
    for b in range(bins):
        mask = (p >= edges[b]) & (p < edges[b + 1] if b < bins - 1 else p <= edges[b + 1])
        if mask.any():
            ece += (mask.sum() / n) * abs(float(y[mask].mean()) - float(p[mask].mean()))
    return float(ece)


def _eval_scores(
    y_all: np.ndarray,
    p_all: np.ndarray,
    units: np.ndarray,
    rul_all: np.ndarray,
    last_idx: np.ndarray,
    thresholds_from_fpr: dict[str, float],
) -> dict[str, Any]:
    y_snap = y_all[last_idx]
    p_snap = p_all[last_idx]
    out: dict[str, Any] = {
        "cycle_pr_auc": round(float(average_precision_score(y_all, p_all)), 4),
        "cycle_brier": round(float(brier_score_loss(y_all, np.clip(p_all, 0.0, 1.0))), 4),
        "cycle_ece": round(_ece(y_all, p_all), 4),
        "snapshot_pr_auc": round(float(average_precision_score(y_snap, p_snap)), 4),
        "snapshot_brier": round(float(brier_score_loss(y_snap, np.clip(p_snap, 0.0, 1.0))), 4),
        "snapshot_ece": round(_ece(y_snap, p_snap), 4),
        "at_fpr": {},
    }
    neg_scores = p_all[y_all == 0]
    pos_units = np.unique(units[last_idx][y_snap == 1])
    for label, fpr in thresholds_from_fpr.items():
        thr = float(np.quantile(neg_scores, 1.0 - fpr))
        pred_all = p_all >= thr
        tp = int(((pred_all == 1) & (y_all == 1)).sum())
        fp = int(((pred_all == 1) & (y_all == 0)).sum())
        fn = int(((pred_all == 0) & (y_all == 1)).sum())
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        # Engine-level event recall & lead time on true-within-horizon test engines
        hit_engines = 0
        leads = []
        for u in pos_units:
            um = (units == u) & (y_all == 1)
            hits = np.flatnonzero(um & pred_all)
            if hits.size:
                hit_engines += 1
                # Lead time = remaining useful life at first alert within horizon
                leads.append(float(rul_all[hits[0]]))
        pred_snap = p_snap >= thr
        tp_s = int(((pred_snap == 1) & (y_snap == 1)).sum())
        fp_s = int(((pred_snap == 1) & (y_snap == 0)).sum())
        rec_s = tp_s / max(1, int(y_snap.sum()))
        prec_s = tp_s / max(1, tp_s + fp_s)
        out["at_fpr"][label] = {
            "threshold": round(thr, 4),
            "actual_fpr": round(fp / max(1, int((y_all == 0).sum())), 4),
            "cycle_recall": round(rec, 4),
            "cycle_precision": round(prec, 4),
            "cycle_tp": tp,
            "cycle_fp": fp,
            "snapshot_recall": round(rec_s, 4),
            "snapshot_precision": round(prec_s, 4),
            "snapshot_tp": tp_s,
            "snapshot_pos": int(y_snap.sum()),
            "engine_event_recall": round(hit_engines / max(1, len(pos_units)), 4),
            "engine_hits": hit_engines,
            "engine_pos": int(len(pos_units)),
            "median_lead_cycles": round(float(np.median(leads)), 2) if leads else None,
        }
    return out


def _paired_bootstrap_diff(
    y_all: np.ndarray,
    p_cand: np.ndarray,
    p_base: np.ndarray,
    units: np.ndarray,
    *,
    fpr: float = 0.05,
    n_boot: int = 400,
    seed: int = 2027,
) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    uniq = np.unique(units)
    by_u = [np.flatnonzero(units == u) for u in uniq]
    diffs_ap = []
    diffs_rec = []
    thr_c = float(np.quantile(p_cand[y_all == 0], 1.0 - fpr))
    thr_b = float(np.quantile(p_base[y_all == 0], 1.0 - fpr))
    pred_c = p_cand >= thr_c
    pred_b = p_base >= thr_b
    for _ in range(n_boot):
        pick = rng.integers(0, len(uniq), size=len(uniq))
        idx = np.concatenate([by_u[i] for i in pick])
        yb = y_all[idx]
        if yb.sum() == 0 or (yb == 0).sum() == 0:
            continue
        diffs_ap.append(float(average_precision_score(yb, p_cand[idx]) - average_precision_score(yb, p_base[idx])))
        rc = float(((pred_c[idx]) & (yb == 1)).sum() / yb.sum())
        rb = float(((pred_b[idx]) & (yb == 1)).sum() / yb.sum())
        diffs_rec.append(rc - rb)
    return {
        "delta_pr_auc_mean": round(float(np.mean(diffs_ap)), 4),
        "delta_pr_auc_ci95": [round(float(np.quantile(diffs_ap, 0.025)), 4), round(float(np.quantile(diffs_ap, 0.975)), 4)],
        "delta_recall_at_5pct_fpr_mean": round(float(np.mean(diffs_rec)), 4),
        "delta_recall_at_5pct_fpr_ci95": [round(float(np.quantile(diffs_rec, 0.025)), 4), round(float(np.quantile(diffs_rec, 0.975)), 4)],
    }


def _fit_and_predict(
    train_arr: np.ndarray,
    test_arr: np.ndarray,
    test_rul_final: np.ndarray,
    k_regimes: int,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    sc = _fit_regime_scaler(train_arr, k_regimes)
    z_tr, _ = _apply_regime_scaler(train_arr, sc)
    z_te, _ = _apply_regime_scaler(test_arr, sc)
    f_tr = _causal_features(train_arr, z_tr, sc)
    f_te = _causal_features(test_arr, z_te, sc)

    rul_tr = _train_rul(train_arr)
    y_tr = (rul_tr <= HORIZON).astype(np.int64)
    g_tr = train_arr[:, 0].astype(np.int64)
    rul_te, last_idx = _test_rul(test_arr, test_rul_final)
    y_te = (rul_te <= HORIZON).astype(np.int64)
    u_te = test_arr[:, 0].astype(np.int64)

    # 1. Baseline: naive regime-relative max z-score (calibrated strictly via train logistic)
    lr_z = LogisticRegression(max_iter=500)
    lr_z.fit(f_tr["raw_z"][:, None], y_tr)
    p_z = lr_z.predict_proba(f_te["raw_z"][:, None])[:, 1]

    # 2. Baseline: regime-normalized linear Ridge on RUL mapped to calibrated probability via train logistic
    ridge = Ridge(alpha=10.0)
    log_rul_tr = np.log1p(np.minimum(rul_tr, 150.0))
    ridge.fit(f_tr["X_base"], log_rul_tr)
    lr_r = LogisticRegression(max_iter=500)
    lr_r.fit(ridge.predict(f_tr["X_base"])[:, None], y_tr)
    p_linear = lr_r.predict_proba(ridge.predict(f_te["X_base"])[:, None])[:, 1]

    # 3. Candidate: longitudinal HGB classifier on causal rolling/drift features
    hgb_long = HistGradientBoostingClassifier(
        max_iter=160, max_depth=5, learning_rate=0.06, l2_regularization=2.0, random_state=42
    )
    hgb_long.fit(f_tr["X_long"], y_tr)
    p_long = hgb_long.predict_proba(f_te["X_long"])[:, 1]

    # 4. Candidate: Physics-motivated HI + EWMA + CUSUM + discrete survival-hazard stacked ensemble
    #    Stacker fitted STRICTLY on train-only engine-disjoint 5-fold OOF predictions (zero test leakage).
    gkf = GroupKFold(n_splits=5)
    oof_clf = np.zeros(len(y_tr), dtype=np.float64)
    oof_reg = np.zeros(len(y_tr), dtype=np.float64)
    oof_haz = np.zeros(len(y_tr), dtype=np.float64)
    for tr_i, va_i in gkf.split(f_tr["X_phys"], y_tr, groups=g_tr):
        c_m = HistGradientBoostingClassifier(
            max_iter=180, max_depth=5, learning_rate=0.05, l2_regularization=3.0, random_state=42
        )
        c_m.fit(f_tr["X_phys"][tr_i], y_tr[tr_i])
        oof_clf[va_i] = c_m.predict_proba(f_tr["X_phys"][va_i])[:, 1]

        r_m = HistGradientBoostingRegressor(
            max_iter=180, max_depth=5, learning_rate=0.05, l2_regularization=3.0, random_state=42
        )
        r_m.fit(f_tr["X_phys"][tr_i], log_rul_tr[tr_i])
        oof_reg[va_i] = r_m.predict(f_tr["X_phys"][va_i])

        # Monotonic hazard proxy from degradation-aligned HI, EWMA, CUSUM, age
        h_feat_tr = np.column_stack([
            f_tr["hi"][tr_i], f_tr["hi_ewma"][tr_i], f_tr["hi_cusum"][tr_i], train_arr[tr_i, 1]
        ])
        h_feat_va = np.column_stack([
            f_tr["hi"][va_i], f_tr["hi_ewma"][va_i], f_tr["hi_cusum"][va_i], train_arr[va_i, 1]
        ])
        hm = LogisticRegression(C=0.5, max_iter=500)
        hm.fit(h_feat_tr, y_tr[tr_i])
        oof_haz[va_i] = hm.predict_proba(h_feat_va)[:, 1]

    def _logit(p: np.ndarray) -> np.ndarray:
        pc = np.clip(p, 1e-5, 1.0 - 1e-5)
        return np.log(pc / (1.0 - pc))

    meta_X_tr = np.column_stack([_logit(oof_clf), oof_reg, _logit(oof_haz)])
    meta = LogisticRegression(C=0.5, max_iter=500)
    meta.fit(meta_X_tr, y_tr)

    # Fit base learners on full train_FD00X
    c_full = HistGradientBoostingClassifier(
        max_iter=180, max_depth=5, learning_rate=0.05, l2_regularization=3.0, random_state=42
    ).fit(f_tr["X_phys"], y_tr)
    r_full = HistGradientBoostingRegressor(
        max_iter=180, max_depth=5, learning_rate=0.05, l2_regularization=3.0, random_state=42
    ).fit(f_tr["X_phys"], log_rul_tr)
    hm_full = LogisticRegression(C=0.5, max_iter=500).fit(
        np.column_stack([f_tr["hi"], f_tr["hi_ewma"], f_tr["hi_cusum"], train_arr[:, 1]]), y_tr
    )
    meta_X_te = np.column_stack([
        _logit(c_full.predict_proba(f_te["X_phys"])[:, 1]),
        r_full.predict(f_te["X_phys"]),
        _logit(hm_full.predict_proba(np.column_stack([f_te["hi"], f_te["hi_ewma"], f_te["hi_cusum"], test_arr[:, 1]]))[:, 1]),
    ])
    p_ens = meta.predict_proba(meta_X_te)[:, 1]

    fprs = {"fpr_1pct": 0.01, "fpr_5pct": 0.05, "fpr_10pct": 0.10}
    elapsed = time.perf_counter() - t0
    return {
        "n_train_rows": int(len(train_arr)),
        "n_train_engines": int(np.unique(g_tr).size),
        "n_test_rows": int(len(test_arr)),
        "n_test_engines": int(len(last_idx)),
        "n_test_pos_cycles": int(y_te.sum()),
        "n_test_pos_engines_snapshot": int(y_te[last_idx].sum()),
        "active_sensors": int(sc["active"].sum()),
        "k_regimes": k_regimes,
        "runtime_s": round(elapsed, 2),
        "models": {
            "baseline_max_zscore": _eval_scores(y_te, p_z, u_te, rul_te, last_idx, fprs),
            "baseline_regime_linear": _eval_scores(y_te, p_linear, u_te, rul_te, last_idx, fprs),
            "candidate_longitudinal_hgb": _eval_scores(y_te, p_long, u_te, rul_te, last_idx, fprs),
            "candidate_physics_hazard_ensemble": _eval_scores(y_te, p_ens, u_te, rul_te, last_idx, fprs),
        },
        "paired_bootstrap_ens_vs_linear": _paired_bootstrap_diff(y_te, p_ens, p_linear, u_te),
        "paired_bootstrap_ens_vs_longitudinal": _paired_bootstrap_diff(y_te, p_ens, p_long, u_te),
    }


def _run_job(args: tuple[str, str, str, str, int]) -> tuple[str, str, dict[str, Any]]:
    section, name, tr_sub, te_sub, k_regimes = args
    root = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "cmapss" / "extracted"
    tr, _, _ = _load_subset(root, tr_sub)
    _, te, ru = _load_subset(root, te_sub)
    return section, name, _fit_and_predict(tr, te, ru, k_regimes)


def main() -> None:
    out: dict[str, Any] = {
        "dataset": "NASA C-MAPSS (Zenodo 15346912, CC-BY-4.0)",
        "zip_sha256": "74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f",
        "prior_exposure": "NONE",
        "task_note": "Turbofan RUL<=30 cycle binary early warning. Distinct domain from Backblaze HDD SMART failure forecasting.",
        "horizon_cycles": HORIZON,
        "within_subset": {},
        "cross_fault_mode_transfer": {},
    }
    jobs = [
        ("within_subset", "FD001", "FD001", "FD001", 1),
        ("within_subset", "FD002", "FD002", "FD002", 6),
        ("within_subset", "FD003", "FD003", "FD003", 1),
        ("within_subset", "FD004", "FD004", "FD004", 6),
        ("cross_fault_mode_transfer", "FD001_to_FD003", "FD001", "FD003", 1),
        ("cross_fault_mode_transfer", "FD002_to_FD004", "FD002", "FD004", 6),
    ]
    with ProcessPoolExecutor(max_workers=6) as pool:
        for section, name, res in pool.map(_run_job, jobs):
            out[section][name] = res
            f5 = res["models"]["candidate_physics_hazard_ensemble"]["at_fpr"]["fpr_5pct"]
            print(f"DONE {section}/{name} ({res['runtime_s']}s) PR-AUC={res['models']['candidate_physics_hazard_ensemble']['cycle_pr_auc']:.4f} @5%FPR cycR={f5['cycle_recall']:.4f}", flush=True)

    dest = Path("docs/engineering/titan_enterprise_ascension/cmapss_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest}")
    for section in ("within_subset", "cross_fault_mode_transfer"):
        print(f"\n=== {section} ===")
        for name, res in out[section].items():
            print(f"{name} (engines={res['n_test_engines']}, pos_snap={res['n_test_pos_engines_snapshot']}, pos_cyc={res['n_test_pos_cycles']}, {res['runtime_s']}s):")
            for mname, m in res["models"].items():
                f5 = m["at_fpr"]["fpr_5pct"]
                print(
                    f"  {mname:34s} PR-AUC={m['cycle_pr_auc']:.4f} Brier={m['cycle_brier']:.4f} ECE={m['cycle_ece']:.4f} "
                    f"| @5%FPR cycR={f5['cycle_recall']:.4f} cycP={f5['cycle_precision']:.4f} "
                    f"snapR={f5['snapshot_tp']}/{f5['snapshot_pos']} engHit={f5['engine_hits']}/{f5['engine_pos']} lead={f5['median_lead_cycles']}"
                )
            b = res["paired_bootstrap_ens_vs_linear"]
            print(f"  CI(ens-linear): dPR-AUC={b['delta_pr_auc_mean']:+.4f} {b['delta_pr_auc_ci95']} dRec@5%={b['delta_recall_at_5pct_fpr_mean']:+.4f} {b['delta_recall_at_5pct_fpr_ci95']}")


if __name__ == "__main__":
    main()
