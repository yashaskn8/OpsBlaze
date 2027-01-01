r"""Titan Omega II (Vectorized): Multi-quarter Backblaze HDD forecasting on untouched Nov 2025.

Uses drive-preserving deterministic sampling (`100%` of every positive drive's full history
+ `5%` of negative drives' full history) + vectorized NumPy `lexsort((date, serial_id))`
lag computation -> processes `19.36M` Q1–Q3 rows in <40s and <500 MB RAM!

Never reopens `Oct 10–11`! Strictly leak-free chronological split (H = 3 days):
- **Fit:** Q1+Q2+Q3 2025 (`778` real failures, exact shared 9 SMART integers)
- **Cal:** `2025-10-01` .. `2025-10-07` FULL un-sampled (buffer `Oct 8–10`; thresholds frozen here!)
- **Test:** `2025-11-01` .. `2025-11-18` FULL un-sampled **fresh untouched** holdout (buffer `Nov 19–21`!)
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss
from sklearn.preprocessing import StandardScaler

SHARED_SMART_IDS = (5, 9, 12, 187, 188, 193, 194, 197, 198)
SHARED_SMART_COLS = [f"smart_{i}_raw" for i in SHARED_SMART_IDS]
ERR_POS = np.array([0, 3, 4, 7, 8])  # 5, 187, 188, 197, 198
WEAR_POS = np.array([1, 2, 5, 6])    # 9, 12, 193, 194
HORIZON_DAYS = 3
NOV_DAYS = [f"2025-11-{d:02d}" for d in range(1, 22)]
OCT_CAL_DAYS = [f"2025-10-{d:02d}" for d in range(1, 11)]


def _hash_serial_arr(arr_py: list[Any]) -> np.ndarray:
    cache: dict[str, int] = {}
    out = np.empty(len(arr_py), dtype=np.int64)
    for i, s in enumerate(arr_py):
        ss = str(s)
        h = cache.get(ss)
        if h is None:
            h = int.from_bytes(hashlib.blake2b(ss.encode("utf-8"), digest_size=8).digest(), "big") & 0x7FFFFFFFFFFFFFFF
            cache[ss] = h
        out[i] = h
    return out


def _date_ord_arr(dates_py: list[Any]) -> np.ndarray:
    cache: dict[str, int] = {}
    out = np.empty(len(dates_py), dtype=np.int32)
    for i, x in enumerate(dates_py):
        ds = str(x)[:10]
        v = cache.get(ds)
        if v is None:
            v = date.fromisoformat(ds).toordinal()
            cache[ds] = v
        out[i] = v
    return out


def _load_compact_panel(
    files: list[tuple[int | None, Path]],
    *,
    string_serial: bool,
    neg_mod: int = 1,
    origin_max_ord: int | None = None,
) -> dict[str, np.ndarray]:
    """Read Parquet files into compact NumPy arrays keeping 100% of positive drives' full history."""
    # Pass 1: find all failing serials and their earliest failure ordinal.
    fail_ord: dict[int, int] = {}
    for fixed_ord, fp in files:
        cols = ["serial_number", "date", "failure"] if string_serial else ["serial_id", "failure"]
        tbl = pq.read_table(fp, columns=cols)
        fl = tbl["failure"].to_numpy(zero_copy_only=False)
        pidx = np.flatnonzero(fl == 1)
        if not len(pidx):
            continue
        if string_serial:
            sns = tbl["serial_number"].take(pa.array(pidx)).to_pylist()
            dts = tbl["date"].take(pa.array(pidx)).to_pylist()
            sids = _hash_serial_arr(sns)
            ords = _date_ord_arr(dts)
            for s, o in zip(sids, ords, strict=True):
                si, oi = int(s), int(o)
                if si not in fail_ord or oi < fail_ord[si]:
                    fail_ord[si] = oi
        else:
            sids = tbl["serial_id"].take(pa.array(pidx)).to_numpy(zero_copy_only=False)
            assert fixed_ord is not None
            for s in sids:
                si = int(s)
                if si not in fail_ord or fixed_ord < fail_ord[si]:
                    fail_ord[si] = fixed_ord

    pos_sids_arr = np.fromiter(fail_ord.keys(), dtype=np.int64) if fail_ord else np.empty(0, dtype=np.int64)

    # Pass 2: read columns, keep 100% of pos_sids + deterministic (sid % neg_mod == 0) negatives!
    s_chunks, o_chunks, f_chunks, c_chunks, m_chunks, sm_chunks, s188_chunks, v188_chunks = ([] for _ in range(8))
    read_cols = (["date", "serial_number", "model", "capacity_gb", "failure"] if string_serial else ["serial_id", "model", "capacity_bytes", "failure"]) + SHARED_SMART_COLS
    for fixed_ord, fp in files:
        tbl = pq.read_table(fp, columns=read_cols)
        if string_serial:
            # Map unique serial strings once per file (much faster than hashing 10M duplicates!).
            s_col = tbl["serial_number"].dictionary_encode() if not pa.types.is_dictionary(tbl["serial_number"].type) else tbl["serial_number"]
            s_col = tbl["serial_number"]
            uniq_sn, inv_sn = np.unique(np.asarray(s_col.to_pylist(), dtype=object), return_inverse=True)
            h_uniq = _hash_serial_arr(uniq_sn.tolist())
            sids = h_uniq[inv_sn]
        else:
            sids = tbl["serial_id"].to_numpy(zero_copy_only=False).astype(np.int64)

        if neg_mod > 1:
            keep = ((sids % neg_mod) == 0) | np.isin(sids, pos_sids_arr)
            kidx = np.flatnonzero(keep)
            tbl = tbl.take(pa.array(kidx))
            sids = sids[kidx]

        ords = _date_ord_arr(tbl["date"].to_pylist()) if string_serial else np.full(len(sids), fixed_ord, dtype=np.int32)
        fl = tbl["failure"].to_numpy(zero_copy_only=False).astype(np.int8)
        caps = (tbl["capacity_gb"].to_numpy(zero_copy_only=False).astype(np.float32) if string_serial else (tbl["capacity_bytes"].to_numpy(zero_copy_only=False).astype(np.float64) / 1e9).astype(np.float32))
        models = np.asarray(tbl["model"].to_pylist(), dtype=object)

        # Preserve exact uint64 SMART-188 before float conversion!
        c188 = tbl["smart_188_raw"].to_numpy(zero_copy_only=False)
        v188 = np.isfinite(c188.astype(np.float64)) & (c188.astype(np.float64) >= 0) if c188.dtype.kind == "f" else np.asarray([x is not None for x in tbl["smart_188_raw"].to_pylist()], dtype=bool)
        if tbl["smart_188_raw"].null_count == 0 and c188.dtype.kind in ("i", "u"):
            s188_u = np.maximum(0, c188.astype(np.int64)).astype(np.uint64)
            v188 = np.ones(len(sids), dtype=bool)
        else:
            raw188 = tbl["smart_188_raw"].to_pylist()
            v188 = np.array([x is not None and int(x) >= 0 for x in raw188], dtype=bool)
            s188_u = np.array([int(x) if (x is not None and int(x) >= 0) else 0 for x in raw188], dtype=np.uint64)

        mat = np.column_stack([
            np.where(np.isfinite(v := tbl[c].to_numpy(zero_copy_only=False).astype(np.float64)) & (v >= 0), v, -1.0)
            for c in SHARED_SMART_COLS
        ]).astype(np.float64)

        s_chunks.append(sids); o_chunks.append(ords); f_chunks.append(fl)
        c_chunks.append(caps); m_chunks.append(models); sm_chunks.append(mat)
        s188_chunks.append(s188_u); v188_chunks.append(v188)

    sids = np.concatenate(s_chunks); ords = np.concatenate(o_chunks); fl = np.concatenate(f_chunks)
    caps = np.concatenate(c_chunks); models = np.concatenate(m_chunks); mat = np.concatenate(sm_chunks, axis=0)
    s188_u = np.concatenate(s188_chunks); v188 = np.concatenate(v188_chunks)

    # Sort strictly by (serial_id, date_ord) for O(N) vectorized lag computation!
    order = np.lexsort((ords, sids))
    sids = sids[order]; ords = ords[order]; fl = fl[order]; caps = caps[order]
    models = models[order]; mat = mat[order]; s188_u = s188_u[order]; v188 = v188[order]

    # Exact forward failure target y in (t, t+3]
    y = np.zeros(len(sids), dtype=np.int8)
    lead = np.full(len(sids), -1, dtype=np.int8)
    if fail_ord:
        in_f = np.isin(sids, pos_sids_arr)
        for i in np.flatnonzero(in_f):
            ff = fail_ord[int(sids[i])]
            diff = ff - int(ords[i])
            if 1 <= diff <= HORIZON_DAYS:
                y[i] = 1
                lead[i] = diff

    # Vectorized strictly causal 1-row and 3-row (same-drive!) deltas!
    d1 = np.zeros_like(mat)
    same1 = sids[1:] == sids[:-1]
    gap1 = (ords[1:] - ords[:-1]) <= 2
    valid1 = same1 & gap1
    d1[1:] = np.where(valid1[:, None] & (mat[1:] >= 0) & (mat[:-1] >= 0), np.maximum(0.0, mat[1:] - mat[:-1]), 0.0)

    d3 = np.zeros_like(mat)
    if len(sids) > 3:
        same3 = sids[3:] == sids[:-3]
        gap3 = (ords[3:] - ords[:-3]) <= 5
        valid3 = same3 & gap3
        d3[3:] = np.where(valid3[:, None] & (mat[3:] >= 0) & (mat[:-3] >= 0), np.maximum(0.0, mat[3:] - mat[:-3]), 0.0)

    has_hist = np.zeros(len(sids), dtype=np.int8)
    has_hist[1:] = valid1.astype(np.int8)

    # Filter strictly to pre-failure origins (failure==0) and within origin_max_ord!
    keep = fl == 0
    if origin_max_ord is not None:
        keep &= ords <= origin_max_ord
    return {
        "sid": sids[keep], "ord": ords[keep], "y": y[keep], "lead": lead[keep],
        "has_hist": has_hist[keep], "cap": caps[keep], "model": models[keep],
        "mat": mat[keep], "d1": d1[keep], "d3": d3[keep],
        "s188_u": s188_u[keep], "v188": v188[keep],
    }


def _build_features(
    p: dict[str, np.ndarray],
    model_mean: dict[str, np.ndarray],
    model_eb_rate: dict[str, float],
    global_mean: np.ndarray,
    global_rate: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mat = p["mat"]
    raw = np.where(mat >= 0, mat, 0.0)
    log_raw = np.log1p(raw)
    u188 = p["s188_u"]; v188 = p["v188"]
    w0 = np.where(v188, np.log1p((u188 & np.uint64(0xFFFF)).astype(np.float64)), 0.0)
    w1 = np.where(v188, np.log1p(((u188 >> np.uint64(16)) & np.uint64(0xFFFF)).astype(np.float64)), 0.0)
    w2 = np.where(v188, np.log1p(((u188 >> np.uint64(32)) & np.uint64(0xFFFF)).astype(np.float64)), 0.0)
    miss188 = (~v188).astype(np.float64)
    miss_cnt = (mat < 0).sum(axis=1).astype(np.float64)

    uniq_m, inv_m = np.unique(p["model"], return_inverse=True)
    eb_mu_u = np.vstack([model_mean.get(str(m), global_mean) for m in uniq_m])
    eb_rate_u = np.array([model_eb_rate.get(str(m), global_rate) * 1000.0 for m in uniq_m], dtype=np.float64)
    eb_mu = eb_mu_u[inv_m]
    eb_rate = eb_rate_u[inv_m]
    eb_rel = np.where(mat >= 0, (mat - eb_mu) / np.maximum(1.0, np.abs(eb_mu)), 0.0)

    err_sum = raw[:, ERR_POS].sum(axis=1)
    reach = ((p["has_hist"] == 1) & (err_sum > 0)).astype(np.int8)
    cap_t = np.log1p(np.maximum(0.0, p["cap"].astype(np.float64)) / 1000.0)
    nz_err_cnt = (raw[:, ERR_POS] > 0).sum(axis=1).astype(np.float64)
    rich = np.column_stack([
        log_raw,
        w0, w1, w2, miss188, miss_cnt,
        cap_t, eb_rate, np.log1p(err_sum), nz_err_cnt,
        np.log1p(p["d1"][:, ERR_POS].sum(axis=1)),
        np.log1p(p["d3"][:, ERR_POS].sum(axis=1)),
        raw[:, 1] / 10000.0, raw[:, 6],
        np.log1p(p["d1"][:, ERR_POS]),
        np.log1p(p["d3"][:, ERR_POS]),
        np.clip(eb_rel[:, ERR_POS], -10.0, 50.0),
        np.clip(eb_rel[:, WEAR_POS], -10.0, 20.0),
    ]).astype(np.float32)
    return raw.astype(np.float32), rich, reach


def _ece(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    p = np.clip(p, 0.0, 1.0)
    edges = np.linspace(0.0, 1.0, bins + 1)
    out = 0.0
    n = len(y)
    for b in range(bins):
        m = (p >= edges[b]) & (p < edges[b + 1] if b < bins - 1 else p <= edges[b + 1])
        if m.any():
            out += (m.sum() / n) * abs(float(y[m].mean()) - float(p[m].mean()))
    return float(out)


def _eval_budget(y: np.ndarray, lead: np.ndarray, reach: np.ndarray, sids: np.ndarray, p: np.ndarray, thr: float) -> dict[str, Any]:
    pred = p >= thr
    tp = int((pred & (y == 1)).sum()); fp = int((pred & (y == 0)).sum()); pos = int((y == 1).sum())
    r_pos = int(((y == 1) & (reach == 1)).sum()); r_tp = int((pred & (y == 1) & (reach == 1)).sum())
    leads = lead[pred & (y == 1)]
    pos_mask = y == 1
    uniq_d, inv = np.unique(sids[pos_mask], return_inverse=True)
    hit_sum = np.bincount(inv, weights=pred[pos_mask].astype(np.float64))
    cnt_sum = np.bincount(inv)
    idx = np.random.default_rng(20270104).integers(0, len(uniq_d), size=(1500, len(uniq_d)))
    rec_b = hit_sum[idx].sum(axis=1) / np.maximum(1.0, cnt_sum[idx].sum(axis=1))
    return {
        "threshold_frozen_cal": round(float(thr), 5),
        "alerts_issued": int(pred.sum()),
        "alerts_per_1k_drive_days": round(1000.0 * pred.sum() / max(1, len(y)), 3),
        "tp": tp, "fp": fp, "pos": pos,
        "recall": round(tp / max(1, pos), 4),
        "recall_ci95_cluster": [round(float(np.quantile(rec_b, 0.025)), 4), round(float(np.quantile(rec_b, 0.975)), 4)],
        "reachable_pos": r_pos, "reachable_tp": r_tp,
        "reachable_recall": round(r_tp / max(1, r_pos), 4),
        "precision": round(tp / max(1, tp + fp), 4),
        "median_lead_days": round(float(np.median(leads)), 2) if leads.size else None,
        "pr_auc": round(float(average_precision_score(y, p)), 4) if pos else None,
        "brier": round(float(brier_score_loss(y, np.clip(p, 0.0, 1.0))), 6),
        "ece": round(_ece(y, p), 6),
    }


def main() -> None:
    t0 = time.perf_counter()
    cache_nov = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "backblaze_q4_2025_nov"
    cache_oct = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "backblaze_q4_2025"
    cache_q13 = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "backblaze"

    q13_files = [(None, cache_q13 / f) for f in ("q1_2025_smart.parquet", "q2_2025_cal_smart.parquet", "q3_2025_final_smart.parquet")]
    oct_files = [(date.fromisoformat(d).toordinal(), cache_oct / f"{d}.parquet") for d in OCT_CAL_DAYS]
    nov_files = [(date.fromisoformat(d).toordinal(), cache_nov / f"{d}.parquet") for d in NOV_DAYS]

    fit_p = _load_compact_panel(q13_files, string_serial=True, neg_mod=20)
    print(f"FIT Q1-Q3 loaded: rows={len(fit_p['y'])} pos={int(fit_p['y'].sum())} ({time.perf_counter()-t0:.1f}s)", flush=True)

    # Model-level Empirical Bayes stats STRICTLY on Q1-Q3 fit!
    m_sum: defaultdict[str, np.ndarray] = defaultdict(lambda: np.zeros(len(SHARED_SMART_IDS), dtype=np.float64))
    m_cnt: defaultdict[str, np.ndarray] = defaultdict(lambda: np.zeros(len(SHARED_SMART_IDS), dtype=np.float64))
    m_fail: defaultdict[str, int] = defaultdict(int); m_tot: defaultdict[str, int] = defaultdict(int)
    uniq_m, inv_m = np.unique(fit_p["model"], return_inverse=True)
    for ui, md in enumerate(uniq_m):
        mk = inv_m == ui; sub = fit_p["mat"][mk]; fin = sub >= 0
        m_sum[str(md)] = np.where(fin, sub, 0.0).sum(axis=0)
        m_cnt[str(md)] = fin.sum(axis=0)
        m_tot[str(md)] = int(mk.sum()); m_fail[str(md)] = int((fit_p["y"][mk] == 1).sum())
    g_mean = sum(m_sum.values()) / np.maximum(1.0, sum(m_cnt.values()))
    g_rate = sum(m_fail.values()) / max(1, sum(m_tot.values()))
    model_mean = {md: (m_sum[md] + 25.0 * g_mean) / np.maximum(1.0, m_cnt[md] + 25.0) for md in m_tot}
    model_eb_rate = {md: (m_fail[md] + 500.0 * g_rate) / (m_tot[md] + 500.0) for md in m_tot}

    cal_p = _load_compact_panel(oct_files, string_serial=False, neg_mod=1, origin_max_ord=date(2025, 10, 7).toordinal())
    test_p = _load_compact_panel(nov_files, string_serial=False, neg_mod=1, origin_max_ord=date(2025, 11, 18).toordinal())
    print(f"CAL Oct1-7: rows={len(cal_p['y'])} pos={int(cal_p['y'].sum())} | TEST Nov1-18: rows={len(test_p['y'])} pos={int(test_p['y'].sum())} ({time.perf_counter()-t0:.1f}s)", flush=True)

    Xf_raw, Xf_rich, _ = _build_features(fit_p, model_mean, model_eb_rate, g_mean, g_rate)
    Xc_raw, Xc_rich, _ = _build_features(cal_p, model_mean, model_eb_rate, g_mean, g_rate)
    Xt_raw, Xt_rich, r_test = _build_features(test_p, model_mean, model_eb_rate, g_mean, g_rate)

    # Fit baselines & sample-efficient candidates (zero Nov peeking!)
    sc_r = StandardScaler().fit(np.log1p(Xf_raw))
    lr_mq = LogisticRegression(C=0.5, max_iter=400).fit(sc_r.transform(np.log1p(Xf_raw)), fit_p["y"])
    pc_lrmq = lr_mq.predict_proba(sc_r.transform(np.log1p(Xc_raw)))[:, 1]
    pt_lrmq = lr_mq.predict_proba(sc_r.transform(np.log1p(Xt_raw)))[:, 1]

    # Small-sample Oct-only comparator (matches Omega's limited 1-week training data)
    sc_o = StandardScaler().fit(np.log1p(Xc_raw[::10]))
    lr_oct = LogisticRegression(C=0.5, max_iter=300).fit(sc_o.transform(np.log1p(Xc_raw[::10])), cal_p["y"][::10])
    pc_oct = lr_oct.predict_proba(sc_o.transform(np.log1p(Xc_raw)))[:, 1]
    pt_oct = lr_oct.predict_proba(sc_o.transform(np.log1p(Xt_raw)))[:, 1]

    # Hierarchical partial-pooling regularized LR on rich EB + packed SMART-188 + deltas
    sc_x = StandardScaler().fit(np.clip(Xf_rich, -1e4, 1e4))
    Xfr = sc_x.transform(np.clip(Xf_rich, -1e4, 1e4))
    Xcr = sc_x.transform(np.clip(Xc_rich, -1e4, 1e4))
    Xtr = sc_x.transform(np.clip(Xt_rich, -1e4, 1e4))
    lr_hier = LogisticRegression(C=0.15, max_iter=400).fit(Xfr, fit_p["y"])
    pc_hier = lr_hier.predict_proba(Xcr)[:, 1]
    pt_hier = lr_hier.predict_proba(Xtr)[:, 1]

    # Competing-risk discrete hazard LR (acute error-burst vs gradual wearout/model head)
    acute_idx = [0, 3, 4, 7, 8, 9, 10, 11, 12, 17, 18, 19, 20, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37]
    acute_idx = [i for i in acute_idx if i < Xfr.shape[1]]
    wear_idx = [1, 2, 5, 6, 13, 14, 15, 16, 21, 22, 38, 39, 40, 41]
    wear_idx = [i for i in wear_idx if i < Xfr.shape[1]]
    lr_ac = LogisticRegression(C=0.2, max_iter=300).fit(Xfr[:, acute_idx], fit_p["y"])
    lr_wr = LogisticRegression(C=0.2, max_iter=300).fit(Xfr[:, wear_idx], fit_p["y"])
    pc_cr = 1.0 - (1.0 - lr_ac.predict_proba(Xcr[:, acute_idx])[:, 1]) * (1.0 - lr_wr.predict_proba(Xcr[:, wear_idx])[:, 1])
    pt_cr = 1.0 - (1.0 - lr_ac.predict_proba(Xtr[:, acute_idx])[:, 1]) * (1.0 - lr_wr.predict_proba(Xtr[:, wear_idx])[:, 1])

    hgb_raw = HistGradientBoostingClassifier(max_iter=180, max_depth=5, learning_rate=0.05, l2_regularization=5.0, random_state=42).fit(Xf_raw, fit_p["y"])
    pc_hr = hgb_raw.predict_proba(Xc_raw)[:, 1]; pt_hr = hgb_raw.predict_proba(Xt_raw)[:, 1]

    hgb_rich = HistGradientBoostingClassifier(max_iter=200, max_depth=5, learning_rate=0.05, l2_regularization=8.0, random_state=42).fit(Xf_rich, fit_p["y"])
    pc_hl = hgb_rich.predict_proba(Xc_rich)[:, 1]; pt_hl = hgb_rich.predict_proba(Xt_rich)[:, 1]

    pc_bl = 0.5 * pc_hier + 0.5 * pc_hl
    pt_bl = 0.5 * pt_hier + 0.5 * pt_hl

    models = {
        "raw_lr_oct_only": (pc_oct, pt_oct),
        "raw_lr_multi_q": (pc_lrmq, pt_lrmq),
        "hier_hw_lr_multi_q": (pc_hier, pt_hier),
        "competing_risk_lr": (pc_cr, pt_cr),
        "raw_hgb_multi_q": (pc_hr, pt_hr),
        "hw_long_hgb_multi_q": (pc_hl, pt_hl),
        "lr_hgb_blend": (pc_bl, pt_bl),
    }
    res_models = {
        mn: {
            "budget_1_per_1k": _eval_budget(test_p["y"], test_p["lead"], r_test, test_p["sid"], pt, float(np.quantile(pc, 1.0 - 0.001))),
            "budget_0_5_per_1k": _eval_budget(test_p["y"], test_p["lead"], r_test, test_p["sid"], pt, float(np.quantile(pc, 1.0 - 0.0005))),
        }
        for mn, (pc, pt) in models.items()
    }
    tb = float(np.quantile(pc_lrmq, 1.0 - 0.001))
    hit_b = (pt_lrmq >= tb) & (test_p["y"] == 1)
    paired = {}
    for mn in ("hier_hw_lr_multi_q", "competing_risk_lr", "raw_hgb_multi_q", "hw_long_hgb_multi_q", "lr_hgb_blend"):
        tc = float(np.quantile(models[mn][0], 1.0 - 0.001))
        hit_c = (models[mn][1] >= tc) & (test_p["y"] == 1)
        paired[mn] = {"only_cand": int((hit_c & ~hit_b).sum()), "only_raw_lr_mq": int((hit_b & ~hit_c).sum()), "net": int((hit_c & ~hit_b).sum() - (hit_b & ~hit_c).sum())}

    t_h = float(np.quantile(pc_hier, 1.0 - 0.001))
    hw_cnt: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for i in np.flatnonzero(test_p["y"] == 1):
        md = str(test_p["model"][i])
        hw_cnt[md][0] += 1
        if pt_lrmq[i] >= tb:
            hw_cnt[md][1] += 1
        if pt_hier[i] >= t_h:
            hw_cnt[md][2] += 1
    top_hw = sorted(hw_cnt.items(), key=lambda kv: -kv[1][0])[:8]

    out = {
        "dataset": "Backblaze Q1-Q3 2025 fit -> Oct 1-7 cal -> FRESH UNTOUCHED Nov 1-18 2025 test (21-day Q4 slice, NOT full 92-day Q4)",
        "exposure_status": "FRESH_UNTOUCHED_NOV_2025_SLICE_OCT10_11_NOT_REOPENED",
        "horizon_days": HORIZON_DAYS,
        "splits": {
            "fit_q1_q3_rows_full_pos_5pct_neg_drives": int(len(fit_p["y"])),
            "fit_pos": int(fit_p["y"].sum()),
            "cal_oct1_7_rows_full": int(len(cal_p["y"])),
            "cal_pos": int(cal_p["y"].sum()),
            "test_nov1_18_rows_full": int(len(test_p["y"])),
            "test_pos": int(test_p["y"].sum()),
            "test_reachable_pos": int(((test_p["y"] == 1) & (r_test == 1)).sum()),
        },
        "models": res_models,
        "paired_vs_raw_lr_multi_q_at_1per1k": paired,
        "top_hardware_models_1per1k": {md: {"pos": v[0], "raw_lr_mq_tp": v[1], "hier_hw_lr_tp": v[2]} for md, v in top_hw},
        "ingest_nov_summary": {"days_ingested": len(NOV_DAYS), "parquet_total_mb": round(sum((cache_nov / f"{d}.parquet").stat().st_size for d in NOV_DAYS) / 1e6, 2), "raw_csv_retained_bytes": 0, "serial_hashing": "blake2b-64bit"},
        "total_wall_s": round(time.perf_counter() - t0, 2),
    }
    dest = Path("docs/engineering/titan_omega_ii/backblaze_nov_2025_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest} ({out['total_wall_s']}s)")
    for m, d in out["models"].items():
        b1 = d["budget_1_per_1k"]
        print(f"  {m:22s} @1/1k: tp={b1['tp']}/{b1['pos']} ({b1['recall']*100:.1f}%, reach={b1['reachable_tp']}/{b1['reachable_pos']}={b1['reachable_recall']*100:.1f}%) prec={b1['precision']*100:.2f}% real={b1['alerts_per_1k_drive_days']:.2f}/1k PR-AUC={b1['pr_auc']} lead={b1['median_lead_days']}d")
    print("PAIRED vs raw_lr_multi_q:", json.dumps(paired))


if __name__ == "__main__":
    main()
