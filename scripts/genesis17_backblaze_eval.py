"""Vectorized Genesis XVII naturally occurring pre-incident prediction on Backblaze Q1 2025 SMART.

Strictly point-in-time (zero future leakage, right-censored final H days of each contiguous block).
Uses NumPy `lexsort` + vectorized shifts (runs over 10.4M rows in seconds with low memory).
Evaluates chronological holdout (`2025-01-01..20` -> `2025-03-18..31`), drive-model-disjoint
holdout, horizons `H = 1, 3, 7` days, matched actual false-alert budgets (`0.1, 1.0, 5.0` per
1,000 healthy drive-days), and precursor-available vs zero-precursor sudden failures.
"""

from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from backend.investigator.calibration import compute_calibration_metrics

CACHE_PQ = Path(os.environ.get("LOCALAPPDATA", ".venv/cache")) / "OpsBlazeCache" / "backblaze" / "q1_2025_smart.parquet"
DOC = Path("docs/engineering/genesis_xvii")
SMART_COLS = (
    "smart_5_raw", "smart_9_raw", "smart_12_raw", "smart_187_raw", "smart_188_raw",
    "smart_192_raw", "smart_193_raw", "smart_194_raw", "smart_197_raw", "smart_198_raw", "smart_199_raw",
)
ERR_IDX = np.array([0, 3, 8, 9], dtype=np.int64)  # smart_5, 187, 197, 198


def _load_block(dates_sorted: list[str]) -> dict[str, Any]:
    want = pa.array(dates_sorted)
    import pyarrow.compute as pc

    tbl = pq.read_table(CACHE_PQ, columns=["date", "serial_number", "model", "capacity_gb", "failure", *SMART_COLS])
    sub = tbl.filter(pc.is_in(tbl.column("date"), value_set=want))
    # Dictionary-encode serial_number & model cleanly in C++ (fast, tiny RAM!).
    sn_dict = pc.dictionary_encode(sub.column("serial_number")).combine_chunks()
    md_dict = pc.dictionary_encode(sub.column("model")).combine_chunks()
    dt_dict = pc.dictionary_encode(sub.column("date")).combine_chunks()
    date_map = {d: i for i, d in enumerate(dates_sorted)}
    dt_lut = np.array([date_map[s] for s in dt_dict.dictionary.to_pylist()], dtype=np.int16)
    day_idx = dt_lut[dt_dict.indices.to_numpy(zero_copy_only=False)]
    sn_id = sn_dict.indices.to_numpy(zero_copy_only=False).astype(np.int32)
    md_id = md_dict.indices.to_numpy(zero_copy_only=False).astype(np.int32)
    models_lut = md_dict.dictionary.to_pylist()
    cap_gb = sub.column("capacity_gb").to_numpy(zero_copy_only=False).astype(np.float32)
    fail = sub.column("failure").to_numpy(zero_copy_only=False).astype(np.int8)
    smart = np.column_stack([sub.column(c).to_numpy(zero_copy_only=False).astype(np.float32) for c in SMART_COLS])

    order = np.lexsort((day_idx, sn_id))
    return {
        "sn_id": sn_id[order],
        "day_idx": day_idx[order],
        "md_id": md_id[order],
        "models_lut": models_lut,
        "cap_gb": cap_gb[order],
        "fail": fail[order],
        "smart": smart[order],
        "n_days": len(dates_sorted),
    }


def build_causal_features(
    blk: dict[str, Any],
    *,
    horizon_days: int,
    neg_keep_ratio: float = 1.0,
    seed: int = 17,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Pure vectorized point-in-time feature builder. Returns `(X, y, sn_id, md_id, lead_days)`."""
    sn = blk["sn_id"]
    day = blk["day_idx"]
    md = blk["md_id"]
    fail = blk["fail"]
    cap = blk["cap_gb"]
    raw = blk["smart"]
    n_days = blk["n_days"]
    n = len(sn)
    max_obs_day = n_days - 1 - horizon_days

    # Find first failure day per sn_id using one vectorized scatter-min!
    n_sn = int(sn.max()) + 1
    fail_day = np.full(n_sn, 32767, dtype=np.int16)
    f_pos = np.flatnonzero(fail == 1)
    if len(f_pos):
        np.minimum.at(fail_day, sn[f_pos], day[f_pos])
    row_fday = fail_day[sn]

    miss = (raw < 0.0).astype(np.float32)
    val = np.log1p(np.maximum(raw, 0.0)).astype(np.float32)

    # Strictly backward 1-row and 3-row shifts masked by identical serial_number!
    same1 = np.zeros(n, dtype=bool)
    same1[1:] = sn[1:] == sn[:-1]
    same3 = np.zeros(n, dtype=bool)
    same3[3:] = sn[3:] == sn[:-3]

    d1 = np.zeros_like(val)
    ok1 = same1[:, None] & (miss < 0.5)
    ok1[1:] &= miss[:-1] < 0.5
    d1[1:] = np.where(ok1[1:], val[1:] - val[:-1], 0.0)

    d3 = np.zeros_like(val)
    ok3 = same3[:, None] & (miss < 0.5)
    ok3[3:] &= miss[:-3] < 0.5
    d3[3:] = np.where(ok3[3:], val[3:] - val[:-3], 0.0)

    # Track serial start index for cumulative error growth slope & days observed so far.
    first_pos = np.empty(n_sn, dtype=np.int64)
    starts = np.flatnonzero(np.r_[True, sn[1:] != sn[:-1]])
    first_pos[sn[starts]] = starts
    fp_row = first_pos[sn]
    age_rows = (np.arange(n, dtype=np.float32) - fp_row.astype(np.float32))
    span_days = np.maximum((day - day[fp_row]).astype(np.float32), 1.0)
    err_v = val[:, ERR_IDX]
    err_0 = val[fp_row[:, None], ERR_IDX[None, :]]
    # Ignore slope if missing at either endpoint
    err_m0 = miss[fp_row[:, None], ERR_IDX[None, :]] > 0.5
    err_m = miss[:, ERR_IDX] > 0.5
    slope = np.sum(np.where(err_m | err_m0, 0.0, np.maximum(err_v - err_0, 0.0)), axis=1) / span_days

    any_err = (np.max(err_v, axis=1) > 0.0).astype(np.float32)
    err_sum = np.sum(err_v, axis=1).astype(np.float32)
    err_d1p = np.sum(np.maximum(d1[:, ERR_IDX], 0.0), axis=1).astype(np.float32)
    err_d3p = np.sum(np.maximum(d3[:, ERR_IDX], 0.0), axis=1).astype(np.float32)
    cap_f = np.log1p(np.maximum(cap, 0.0)).astype(np.float32)

    # Strict eligibility: right-censored at max_obs_day, NOT already failed on or before `day`!
    elig = (day <= max_obs_day) & (day < row_fday)
    lead = np.where(row_fday < 32767, row_fday - day, 0).astype(np.int16)
    y = ((row_fday < 32767) & (lead >= 1) & (lead <= horizon_days)).astype(np.int8)

    if neg_keep_ratio < 1.0:
        rng = np.random.default_rng(seed)
        is_fail_sn = fail_day < 32767
        keep_sn = is_fail_sn | (rng.random(n_sn) < neg_keep_ratio)
        elig &= keep_sn[sn]

    idx = np.flatnonzero(elig)
    X = np.empty((len(idx), 51), dtype=np.float32)
    X[:, 0:11] = val[idx]
    X[:, 11:22] = miss[idx]
    X[:, 22:33] = d1[idx]
    X[:, 33:44] = d3[idx]
    X[:, 44] = any_err[idx]
    X[:, 45] = err_sum[idx]
    X[:, 46] = err_d1p[idx]
    X[:, 47] = err_d3p[idx]
    X[:, 48] = cap_f[idx]
    X[:, 49] = age_rows[idx]
    X[:, 50] = slope[idx]
    return X, y[idx], sn[idx], md[idx], lead[idx]


def _eval_scores(
    y: np.ndarray,
    probs: np.ndarray,
    sn: np.ndarray,
    lead: np.ndarray,
    err_flag: np.ndarray,
) -> dict[str, Any]:
    base_rate = float(np.mean(y))
    pr_auc = float(average_precision_score(y, probs)) if y.sum() > 0 else 0.0
    roc_auc = float(roc_auc_score(y, probs)) if 0 < y.sum() < len(y) else 0.5
    p_clip = np.clip(probs, 0.0, 1.0)
    brier = float(brier_score_loss(y, p_clip))
    bss = 1.0 - brier / max(base_rate * (1.0 - base_rate), 1e-12)
    # Sample at most 200k rows deterministically for calibration ECE speed (exact mean prob unaffected)
    if len(y) > 200_000:
        pick = np.linspace(0, len(y) - 1, 200_000, dtype=int)
        cal = compute_calibration_metrics(p_clip[pick].tolist(), y[pick].tolist())
    else:
        cal = compute_calibration_metrics(p_clip.tolist(), y.tolist())

    neg_mask = y == 0
    neg_probs = probs[neg_mask]
    n_neg = int(neg_mask.sum())
    pos_idx = np.flatnonzero(y == 1)
    by_fail_sn: dict[int, list[int]] = defaultdict(list)
    for i in pos_idx:
        by_fail_sn[int(sn[i])].append(int(i))
    fail_sns = sorted(by_fail_sn)
    precursor_present = {s for s in fail_sns if any(err_flag[i] > 0.5 for i in by_fail_sn[s])}

    budgets: dict[str, Any] = {}
    for fa_per_1k in (0.1, 1.0, 5.0):
        q = max(0.0, min(1.0, 1.0 - fa_per_1k / 1000.0))
        thr = float(np.quantile(neg_probs, q))
        pred = probs > thr
        fa_n = int(np.sum(pred & neg_mask))
        tp_n = int(np.sum(pred & (y == 1)))
        if fa_n == 0 and np.sum((probs >= thr) & neg_mask) <= max(1, int(2.0 * fa_per_1k * n_neg / 1000.0)):
            pred = probs >= thr
            fa_n = int(np.sum(pred & neg_mask))
            tp_n = int(np.sum(pred & (y == 1)))
        ev_hit = ev_prec = ev_zero = 0
        ev_leads: list[int] = []
        for s in fail_sns:
            hits = [i for i in by_fail_sn[s] if pred[i]]
            if hits:
                ev_hit += 1
                if s in precursor_present:
                    ev_prec += 1
                else:
                    ev_zero += 1
                ev_leads.append(int(max(lead[i] for i in hits)))
        prec = tp_n / max(tp_n + fa_n, 1)
        rec = tp_n / max(int(y.sum()), 1)
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        budgets[f"fa_{fa_per_1k}_per_1k"] = {
            "thr": round(thr, 5),
            "actual_fa_per_1k_drive_days": round(1000.0 * fa_n / max(n_neg, 1), 3),
            "row_precision": round(prec, 4),
            "row_recall": round(rec, 4),
            "row_f1": round(f1, 4),
            "event_recall": f"{ev_hit}/{len(fail_sns)}",
            "event_recall_rate": round(ev_hit / max(len(fail_sns), 1), 4),
            "precursor_event_recall": f"{ev_prec}/{len(precursor_present)}",
            "zero_precursor_event_recall": f"{ev_zero}/{len(fail_sns) - len(precursor_present)}",
            "mean_lead_days": round(float(np.mean(ev_leads)), 2) if ev_leads else None,
        }
    return {
        "n_rows": int(len(y)),
        "n_pos_rows": int(y.sum()),
        "n_fail_events": len(fail_sns),
        "n_precursor_events": len(precursor_present),
        "n_zero_precursor_events": len(fail_sns) - len(precursor_present),
        "base_rate": round(base_rate, 6),
        "pr_auc": round(pr_auc, 4),
        "pr_auc_lift": round(pr_auc / max(base_rate, 1e-9), 1),
        "roc_auc": round(roc_auc, 4),
        "brier": round(brier, 6),
        "brier_skill": round(bss, 4),
        "ece": round(cal["ece"], 5),
        "budgets": budgets,
    }


def main() -> None:
    t0 = time.perf_counter()
    manifest = json.loads((CACHE_PQ.parent / "manifest.json").read_text(encoding="utf-8"))
    train_dates = sorted(manifest["train_days"])
    test_dates = sorted(manifest["test_days"])
    tr_blk = _load_block(train_dates)
    te_blk = _load_block(test_dates)
    print(f"Loaded blocks in {time.perf_counter()-t0:.2f}s (train={len(tr_blk['sn_id'])}, test={len(te_blk['sn_id'])})", flush=True)

    results: dict[str, Any] = {
        "protocol": "opsblaze-genesis-xvii-backblaze-q1-2025-natural-precursors",
        "source_parquet_sha256": manifest["parquet_sha256"],
        "train_days": train_dates,
        "test_days": test_dates,
        "horizons": {},
    }
    prior_ratio = 0.20
    prior_shift = float(np.log(prior_ratio))

    for H in (1, 3, 7):
        th = time.perf_counter()
        Xtr, ytr, _, _, _ = build_causal_features(tr_blk, horizon_days=H, neg_keep_ratio=prior_ratio, seed=17 + H)
        Xte, yte, sn_te, md_te, ld_te = build_causal_features(te_blk, horizon_days=H, neg_keep_ratio=1.0, seed=100 + H)
        print(f"\n=== H={H}d built in {time.perf_counter()-th:.2f}s | Xtr={Xtr.shape} pos={int(ytr.sum())} | Xte={Xte.shape} pos={int(yte.sum())} ===", flush=True)

        p_s5 = (Xte[:, 0] > 0.0).astype(np.float64) * 0.10
        p_any = (Xte[:, 44] > 0.5).astype(np.float64) * 0.05 + 0.005 * np.minimum(Xte[:, 45], 20.0)
        p_delta = np.clip(0.05 * Xte[:, 46] + 0.03 * Xte[:, 47] + 0.005 * Xte[:, 45], 0.0, 0.99)

        mu = Xtr.mean(0)
        sd = np.maximum(Xtr.std(0), 1e-6)
        lr = LogisticRegression(C=0.2, max_iter=300)
        lr.fit((Xtr - mu) / sd, ytr)
        p_lr = 1.0 / (1.0 + np.exp(-np.clip(lr.decision_function((Xte - mu) / sd) + prior_shift, -30.0, 30.0)))

        gb = HistGradientBoostingClassifier(max_depth=5, max_iter=180, learning_rate=0.06, l2_regularization=5.0, random_state=17)
        gb.fit(Xtr, ytr)
        p_raw_gb = np.clip(gb.predict_proba(Xte)[:, 1], 1e-7, 1.0 - 1e-7)
        p_gb = 1.0 / (1.0 + np.exp(-np.clip(np.log(p_raw_gb / (1.0 - p_raw_gb)) + prior_shift, -30.0, 30.0)))

        h_out: dict[str, Any] = {}
        for mname, probs in (
            ("rule_smart5_gt0", p_s5),
            ("rule_any_err_severity", p_any),
            ("rule_err_growth_delta", p_delta),
            ("logistic_hazard", p_lr),
            ("hgb_multilag_hazard", p_gb),
        ):
            ev = _eval_scores(yte, probs, sn_te, ld_te, Xte[:, 44])
            h_out[mname] = ev
            b1 = ev["budgets"]["fa_1.0_per_1k"]
            print(f"  {mname:22s}: PR-AUC={ev['pr_auc']:.4f} ({ev['pr_auc_lift']:6.1f}x) ROC={ev['roc_auc']:.4f} BSS={ev['brier_skill']:+.4f} ECE={ev['ece']:.5f} | @1FA/1k: ev={b1['event_recall']} prec={b1['precursor_event_recall']} zero={b1['zero_precursor_event_recall']} lead={b1['mean_lead_days']}d fa={b1['actual_fa_per_1k_drive_days']}", flush=True)

        if H == 3:
            seen_models = set(tr_blk["models_lut"][i] for i in np.unique(tr_blk["md_id"]))
            te_mnames = te_blk["models_lut"]
            unseen_id = np.array([m not in seen_models for m in te_mnames], dtype=bool)
            um = unseen_id[md_te]
            if um.sum() > 1000 and yte[um].sum() >= 3:
                h_out["unseen_drive_models_hgb"] = _eval_scores(yte[um], p_gb[um], sn_te[um], ld_te[um], Xte[um, 44])
                print(f"  UNSEEN_MODELS_HGB (n={int(um.sum())}, pos={int(yte[um].sum())}): PR-AUC={h_out['unseen_drive_models_hgb']['pr_auc']} @1FA/1k={h_out['unseen_drive_models_hgb']['budgets']['fa_1.0_per_1k']}", flush=True)
            else:
                h_out["unseen_drive_models_note"] = f"only {int(um.sum())} rows / {int(yte[um].sum())} pos from unseen models in Mar 2025"

        results["horizons"][f"H_{H}d"] = h_out

    results["wall_s"] = round(time.perf_counter() - t0, 2)
    DOC.mkdir(parents=True, exist_ok=True)
    (DOC / "backblaze_q1_2025_results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"\nDONE backblaze_q1_2025_results.json in {results['wall_s']}s", flush=True)


if __name__ == "__main__":
    main()
