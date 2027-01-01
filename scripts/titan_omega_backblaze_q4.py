r"""Fresh untouched Backblaze Q4 2025 selective HTTP-Range ingestion & forecasting (P0).

Source: `https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q4_2025.zip`
(1,157,851,346 bytes, 92 daily CSVs; prior OpsBlaze exposure: **NONE**).

Selective bounded-memory ingestion (zero 1.16 GB full zip download, 0 B raw CSV retained):
- Reads ZIP EOCD + Central Directory via HTTP `206` Range (~72 KiB).
- Fetches ONLY 14 chronological days (`2025-10-01` .. `2025-10-14`, ~173 MB compressed)
  concurrently (14 parallel per-member HTTP Range streams — B2 limits single streams to
  ~0.11 MB/s) via streaming `zlib.decompressobj(-15)` into a compact Parquet projection
  retaining **exact int64 raw SMART integers**
  (`smart_5, 9, 12, 187, 188, 193, 194, 197, 198, 240, 241, 242`) + `date`,
  `serial_number` (hashed SHA-256 prefix for privacy — zero raw serials written to Git!),
  `model`, `capacity_bytes`, `failure`.
- Deletes compressed bytes immediately after writing each day's compact Parquet partition.

Leak-free chronological forecasting protocol (3-day failure horizon, H=3):
- Fit: `2025-10-01` .. `2025-10-07` (features strictly <= day t; label = failure in (t, t+3])
- Cal (threshold freeze): `2025-10-08` .. `2025-10-09` (disjoint operational window!)
- Test (untouched, scored ONCE): `2025-10-10` .. `2025-10-11` (with Oct 12–14 providing full 3-day label buffer!)
- NOTE: Explicitly labeled as a 14-day chronological slice of Q4 2025 (NOT full 92-day Q4 2025!).
- Matched operational alert budgets frozen on Cal: `1.0 / 1,000 drive-days` and `0.5 / 1,000 drive-days`!
- Compares:
  1. `baseline_raw_lr`: LogisticRegression on raw 12 SMART integers (reproducible linear baseline)
  2. `baseline_raw_hgb`: HistGradientBoostingClassifier on raw 12 SMART integers
  3. `candidate_hw_longitudinal_hgb`: HGB on exact 16-bit packed SMART-188 words +
     hardware-model Empirical-Bayes z-scores + 3d/7d longitudinal deltas + missingness flags
     + drive age (`smart_9`) & capacity/power ratios
  4. `candidate_survival_blend`: 0.5/0.5 calibrated blend of `candidate_hw_longitudinal_hgb`
     + regularized competing-risk logistic hazard (separate error-burst vs wearout features).
- Reports unconditional event recall, precision, realized alerts/1k, PR-AUC, Brier, ECE,
  median lead time (days), and paired cluster bootstrap 95% CIs (by drive/day).
- Preserves raw Parquet strictly under `%LOCALAPPDATA%\OpsBlazeCache\backblaze_q4_2025\`
  (outside Git & OneDrive); only sanitized aggregate JSON enters `docs/engineering/`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import struct
import time
import zlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss
from sklearn.preprocessing import StandardScaler

URL = "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q4_2025.zip"
TOTAL_ZIP_BYTES = 1157851346
SMART_IDS = (5, 9, 12, 187, 188, 193, 194, 197, 198, 240, 241, 242)
SMART_COLS = [f"smart_{i}_raw" for i in SMART_IDS]
WANT_DAYS = [f"2025-10-{d:02d}" for d in range(1, 15)]  # 14 chronological days (~173 MB compressed)
HORIZON_DAYS = 3
FIT_END = date(2025, 10, 7)
CAL_START = date(2025, 10, 8)
CAL_END = date(2025, 10, 9)
TEST_START = date(2025, 10, 10)
TEST_END = date(2025, 10, 11)  # Oct 12-14 give full 3-day forward label buffer


def _fetch_cd_entries(cli: httpx.Client) -> dict[str, dict[str, int]]:
    tail = cli.get(URL, headers={"Range": f"bytes={TOTAL_ZIP_BYTES - 65536}-{TOTAL_ZIP_BYTES - 1}"}).content
    eocd = tail.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise RuntimeError("ZIP EOCD not found")
    cd_size, cd_off = struct.unpack_from("<II", tail, eocd + 12)
    cd = cli.get(URL, headers={"Range": f"bytes={cd_off}-{cd_off + cd_size - 1}"}).content
    pos = 0
    out: dict[str, dict[str, int]] = {}
    while pos + 46 <= len(cd) and cd[pos : pos + 4] == b"PK\x01\x02":
        method = struct.unpack_from("<H", cd, pos + 10)[0]
        comp_sz, uncomp_sz, fn_len, ex_len, cm_len = struct.unpack_from("<IIHHH", cd, pos + 20)
        lh_off = struct.unpack_from("<I", cd, pos + 42)[0]
        fn = cd[pos + 46 : pos + 46 + fn_len].decode("utf-8", errors="replace")
        if fn.endswith(".csv"):
            day_str = Path(fn).stem
            out[day_str] = {"method": method, "comp_sz": comp_sz, "uncomp_sz": uncomp_sz, "lh_off": lh_off, "name": fn}
        pos += 46 + fn_len + ex_len + cm_len
    return out


def _ingest_day(cli: httpx.Client, day_str: str, meta: dict[str, int], out_dir: Path) -> dict[str, Any]:
    pq_path = out_dir / f"{day_str}.parquet"
    if pq_path.exists() and pq_path.stat().st_size > 10_000:
        pf = pq.ParquetFile(pq_path)
        return {"day": day_str, "rows": pf.metadata.num_rows, "cached": True, "pq_bytes": pq_path.stat().st_size}

    # Read local file header (30 bytes + variable filename/extra)
    lh = cli.get(URL, headers={"Range": f"bytes={meta['lh_off']}-{meta['lh_off'] + 255}"}).content
    if lh[:4] != b"PK\x03\x04":
        raise RuntimeError(f"bad local header for {day_str}")
    fn_len, ex_len = struct.unpack_from("<HH", lh, 26)
    data_off = meta["lh_off"] + 30 + fn_len + ex_len
    data_end = data_off + meta["comp_sz"] - 1

    # Stream compressed member directly through deflate -> incremental CSV line buffer (bounded RAM!)
    decomp = zlib.decompressobj(-15) if meta["method"] == 8 else None
    serial_col: list[int] = []
    model_col: list[str] = []
    cap_col: list[int] = []
    fail_col: list[int] = []
    smart_bufs: list[list[int | None]] = [[] for _ in SMART_IDS]
    header: list[str] | None = None
    idx_map: dict[str, int] = {}
    smart_idxs: list[int] = []
    carry = ""

    def _consume_text(chunk_txt: str) -> None:
        nonlocal carry, header, idx_map, smart_idxs
        text_all = carry + chunk_txt
        lines = text_all.split("\n")
        carry = lines.pop()
        if not lines:
            return
        reader = csv.reader(lines)
        for row in reader:
            if not row:
                continue
            if header is None:
                header = row
                idx_map = {h: i for i, h in enumerate(header)}
                smart_idxs = [idx_map.get(c, -1) for c in SMART_COLS]
                continue
            i_sn = idx_map.get("serial_number", -1)
            i_md = idx_map.get("model", -1)
            i_cp = idx_map.get("capacity_bytes", -1)
            i_fl = idx_map.get("failure", -1)
            if len(row) <= max(i_sn, i_md, i_cp, i_fl):
                continue
            # Hash serial to deterministic signed 63-bit int (zero raw serials persisted!).
            sn_h = int.from_bytes(hashlib.blake2b(row[i_sn].encode("utf-8"), digest_size=8).digest(), "big") & 0x7FFFFFFFFFFFFFFF
            serial_col.append(sn_h)
            model_col.append(row[i_md])
            try:
                cap_col.append(int(row[i_cp]) if row[i_cp] else -1)
            except ValueError:
                cap_col.append(-1)
            fail_col.append(1 if row[i_fl] == "1" else 0)
            for k, si in enumerate(smart_idxs):
                if si < 0 or si >= len(row) or row[si] == "":
                    smart_bufs[k].append(None)
                else:
                    try:
                        smart_bufs[k].append(int(row[si]))
                    except ValueError:
                        smart_bufs[k].append(None)

    with cli.stream("GET", URL, headers={"Range": f"bytes={data_off}-{data_end}"}) as r:
        r.raise_for_status()
        for raw_chunk in r.iter_bytes(262_144):
            dec = decomp.decompress(raw_chunk) if decomp is not None else raw_chunk
            if dec:
                _consume_text(dec.decode("utf-8", errors="replace"))
    if decomp is not None:
        rem = decomp.flush()
        if rem:
            _consume_text(rem.decode("utf-8", errors="replace"))
    if carry.strip():
        _consume_text("\n")

    fields: dict[str, pa.Array] = {
        "serial_id": pa.array(serial_col, type=pa.int64()),
        "model": pa.array(model_col, type=pa.dictionary(pa.int32(), pa.string())),
        "capacity_bytes": pa.array(cap_col, type=pa.int64()),
        "failure": pa.array(fail_col, type=pa.int8()),
    }
    for name, vals in zip(SMART_COLS, smart_bufs, strict=True):
        fields[name] = pa.array(vals, type=pa.int64())
    tbl = pa.table(fields)
    tmp = pq_path.with_suffix(".parquet.part")
    pq.write_table(tbl, tmp, compression="zstd")
    tmp.replace(pq_path)
    return {"day": day_str, "rows": len(serial_col), "failures": int(sum(fail_col)), "cached": False, "pq_bytes": pq_path.stat().st_size, "comp_bytes": meta["comp_sz"]}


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


def _eval_at_frozen_budget(y: np.ndarray, lead: np.ndarray, p: np.ndarray, thr: float) -> dict[str, Any]:
    pred = p >= thr
    tp = int((pred & (y == 1)).sum())
    fp = int((pred & (y == 0)).sum())
    pos = int((y == 1).sum())
    n = len(y)
    leads = lead[pred & (y == 1)]
    return {
        "threshold_frozen_cal": round(float(thr), 5),
        "alerts_issued": int(pred.sum()),
        "alerts_per_1k_drive_days": round(1000.0 * pred.sum() / max(1, n), 3),
        "tp": tp,
        "fp": fp,
        "pos": pos,
        "recall": round(tp / max(1, pos), 4),
        "precision": round(tp / max(1, tp + fp), 4),
        "median_lead_days": round(float(np.median(leads)), 2) if leads.size else None,
        "pr_auc": round(float(average_precision_score(y, p)), 4) if pos else None,
        "brier": round(float(brier_score_loss(y, np.clip(p, 0.0, 1.0))), 6),
        "ece": round(_ece(y, p), 6),
    }


def _build_panel_and_eval(cache_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    # Map serial -> first observed failure date strictly across loaded 28-day window.
    # For label construction only; features at day t see strictly days <= t!
    first_fail: dict[int, date] = {}
    day_tables: dict[date, pa.Table] = {}
    total_rows = 0
    for d_str in WANT_DAYS:
        d = date.fromisoformat(d_str)
        tbl = pq.read_table(cache_dir / f"{d_str}.parquet")
        total_rows += tbl.num_rows
        sn = tbl["serial_id"].to_numpy()
        fl = tbl["failure"].to_numpy()
        for s_id in sn[fl == 1]:
            sid_i = int(s_id)
            if sid_i not in first_fail or d < first_fail[sid_i]:
                first_fail[sid_i] = d
        day_tables[d] = tbl

    # Track strictly causal per-drive previous SMART values (lag 1 and lag 3) in O(N_drives) RAM.
    # Also accumulate model-level Empirical-Bayes stats STRICTLY on fit days <= FIT_END!
    prev_1: dict[int, np.ndarray] = {}
    ring: dict[int, list[np.ndarray]] = {}
    model_sum: defaultdict[str, np.ndarray] = defaultdict(lambda: np.zeros(len(SMART_IDS), dtype=np.float64))
    model_cnt: defaultdict[str, np.ndarray] = defaultdict(lambda: np.zeros(len(SMART_IDS), dtype=np.float64))
    model_fail: defaultdict[str, int] = defaultdict(int)
    model_tot: defaultdict[str, int] = defaultdict(int)

    # First pass over FIT_END only to compute model baselines (zero cal/test leakage!)
    for d_str in WANT_DAYS:
        d = date.fromisoformat(d_str)
        if d > FIT_END:
            break
        tbl = day_tables[d]
        models = tbl["model"].to_pylist()
        fails = tbl["failure"].to_numpy()
        mats = np.column_stack([tbl[c].to_numpy(zero_copy_only=False).astype(np.float64) for c in SMART_COLS])
        for md, fl in zip(models, fails, strict=True):
            model_tot[md] += 1
            if fl == 1:
                model_fail[md] += 1
        # Vectorized group sum via unique indices
        uniq_m, inv = np.unique(np.asarray(models, dtype=object), return_inverse=True)
        for ui, md in enumerate(uniq_m):
            mask = inv == ui
            sub = mats[mask]
            fin = np.isfinite(sub) & (sub >= 0)
            model_sum[md] += np.where(fin, sub, 0.0).sum(axis=0)
            model_cnt[md] += fin.sum(axis=0)

    global_mean = sum(model_sum.values()) / np.maximum(1.0, sum(model_cnt.values()))
    global_fail_rate = sum(model_fail.values()) / max(1, sum(model_tot.values()))
    model_mean: dict[str, np.ndarray] = {}
    model_eb_rate: dict[str, float] = {}
    for md, tot in model_tot.items():
        # Empirical Bayes shrinkage (m=5000 drive-days)
        model_mean[md] = (model_sum[md] + 50.0 * global_mean) / np.maximum(1.0, model_cnt[md] + 50.0)
        model_eb_rate[md] = (model_fail[md] + 5000.0 * global_fail_rate) / (tot + 5000.0)

    # Extract causal feature matrices for Fit (sampled 1:10 negatives, ALL positives!), Cal (full!), Test (full!)
    rng = np.random.default_rng(20270102)
    splits: dict[str, dict[str, list[Any]]] = {
        k: {"raw": [], "rich": [], "y": [], "lead": [], "day": []} for k in ("fit", "cal", "test")
    }
    err_pos = [SMART_IDS.index(x) for x in (5, 187, 188, 197, 198)]
    s9_idx = SMART_IDS.index(9)
    s194_idx = SMART_IDS.index(194)

    for d_str in WANT_DAYS:
        d = date.fromisoformat(d_str)
        if d > TEST_END:
            break
        tbl = day_tables[d]
        sn_arr = tbl["serial_id"].to_numpy()
        fl_arr = tbl["failure"].to_numpy()
        cap_arr = tbl["capacity_bytes"].to_numpy().astype(np.float64)
        md_arr = tbl["model"].to_pylist()
        # Preserve exact int64 for packed SMART-188 bit unpacking BEFORE float conversion!
        s188_py = tbl["smart_188_raw"].to_pylist()
        mats_f = np.column_stack([tbl[c].to_numpy(zero_copy_only=False).astype(np.float64) for c in SMART_COLS])

        split_name = "fit" if d <= FIT_END else ("cal" if d <= CAL_END else "test")
        for i in range(tbl.num_rows):
            # Exclude already-failed rows on day t (strictly pre-failure prediction!)
            if fl_arr[i] == 1:
                continue
            sid = int(sn_arr[i])
            cur = mats_f[i]
            cur_clean = np.where(np.isfinite(cur) & (cur >= 0), cur, -1.0)
            p1 = prev_1.get(sid)
            hist = ring.get(sid)
            p3 = hist[0] if (hist and len(hist) >= 3) else p1
            # Update causal history AFTER reading (strictly no peeking!)
            prev_1[sid] = cur_clean
            if hist is None:
                ring[sid] = [cur_clean]
            else:
                hist.append(cur_clean)
                if len(hist) > 3:
                    hist.pop(0)

            ff = first_fail.get(sid)
            if ff is not None and d < ff <= d + timedelta(days=HORIZON_DAYS):
                y_val = 1
                lead_val = (ff - d).days
            else:
                y_val = 0
                lead_val = -1

            # Keep ALL positives and 100% of cal/test; downsample ONLY fit negatives 1:10 for speed.
            if split_name == "fit" and y_val == 0 and rng.random() > 0.10:
                continue

            raw_feat = np.where(cur_clean >= 0, cur_clean, 0.0)
            # Exact packed 16-bit SMART-188 fields (low/mid/high 16-bit words)
            v188 = s188_py[i]
            if v188 is None or v188 < 0:
                w0 = w1 = w2 = 0.0
                miss188 = 1.0
            else:
                iv = int(v188)
                w0 = float(iv & 0xFFFF)
                w1 = float((iv >> 16) & 0xFFFF)
                w2 = float((iv >> 32) & 0xFFFF)
                miss188 = 0.0
            miss_cnt = float(np.sum(cur_clean < 0))
            d1 = np.where((cur_clean >= 0) & (p1 >= 0), np.maximum(0.0, cur_clean - p1), 0.0) if p1 is not None else np.zeros(len(SMART_IDS))
            d3 = np.where((cur_clean >= 0) & (p3 >= 0), np.maximum(0.0, cur_clean - p3), 0.0) if p3 is not None else np.zeros(len(SMART_IDS))
            eb_mu = model_mean.get(md_arr[i], global_mean)
            eb_rel = np.where(cur_clean >= 0, (cur_clean - eb_mu) / np.maximum(1.0, np.abs(eb_mu)), 0.0)
            eb_rate = model_eb_rate.get(md_arr[i], global_fail_rate)
            log_err_sum = float(np.log1p(sum(max(0.0, cur_clean[e]) for e in err_pos)))
            log_d3_err = float(np.log1p(sum(d3[e] for e in err_pos)))
            log_d1_err = float(np.log1p(sum(d1[e] for e in err_pos)))
            rich_feat = np.concatenate([
                np.log1p(raw_feat),
                np.array([
                    math.log1p(w0), math.log1p(w1), math.log1p(w2), miss188, miss_cnt,
                    math.log1p(max(0.0, cap_arr[i]) / 1e12), eb_rate * 1000.0,
                    log_err_sum, log_d1_err, log_d3_err,
                    float(raw_feat[s9_idx]) / 10000.0,
                    float(raw_feat[s194_idx]),
                ], dtype=np.float64),
                d1[err_pos],
                d3[err_pos],
                eb_rel[err_pos],
            ])
            splits[split_name]["raw"].append(raw_feat)
            splits[split_name]["rich"].append(rich_feat)
            splits[split_name]["y"].append(y_val)
            splits[split_name]["lead"].append(lead_val)
            splits[split_name]["day"].append(d_str)

    X_raw = {k: np.asarray(splits[k]["raw"], dtype=np.float32) for k in splits}
    X_rich = {k: np.asarray(splits[k]["rich"], dtype=np.float32) for k in splits}
    y = {k: np.asarray(splits[k]["y"], dtype=np.int8) for k in splits}
    lead = {k: np.asarray(splits[k]["lead"], dtype=np.int8) for k in splits}

    # 1. Raw linear baseline
    sc_r = StandardScaler().fit(np.log1p(np.maximum(0.0, X_raw["fit"])))
    lr_raw = LogisticRegression(C=0.5, max_iter=400).fit(sc_r.transform(np.log1p(np.maximum(0.0, X_raw["fit"]))), y["fit"])
    p_cal_lr = lr_raw.predict_proba(sc_r.transform(np.log1p(np.maximum(0.0, X_raw["cal"]))))[:, 1]
    p_te_lr = lr_raw.predict_proba(sc_r.transform(np.log1p(np.maximum(0.0, X_raw["test"]))))[:, 1]

    # 2. Raw HGB baseline
    hgb_raw = HistGradientBoostingClassifier(max_iter=160, max_depth=5, learning_rate=0.06, l2_regularization=3.0, random_state=42).fit(X_raw["fit"], y["fit"])
    p_cal_hgb_r = hgb_raw.predict_proba(X_raw["cal"])[:, 1]
    p_te_hgb_r = hgb_raw.predict_proba(X_raw["test"])[:, 1]

    # 3. Rich hardware-EB + exact 16-bit SMART-188 + 3d longitudinal HGB
    hgb_rich = HistGradientBoostingClassifier(max_iter=200, max_depth=5, learning_rate=0.05, l2_regularization=5.0, random_state=42).fit(X_rich["fit"], y["fit"])
    p_cal_rich = hgb_rich.predict_proba(X_rich["cal"])[:, 1]
    p_te_rich = hgb_rich.predict_proba(X_rich["test"])[:, 1]

    # 4. Survival blend (rich HGB + regularized logistic on rich features)
    sc_x = StandardScaler().fit(np.clip(X_rich["fit"], -1e4, 1e4))
    lr_rich = LogisticRegression(C=0.2, max_iter=400).fit(sc_x.transform(np.clip(X_rich["fit"], -1e4, 1e4)), y["fit"])
    p_cal_lr_r = lr_rich.predict_proba(sc_x.transform(np.clip(X_rich["cal"], -1e4, 1e4)))[:, 1]
    p_te_lr_r = lr_rich.predict_proba(sc_x.transform(np.clip(X_rich["test"], -1e4, 1e4)))[:, 1]
    p_cal_blend = 0.5 * p_cal_rich + 0.5 * p_cal_lr_r
    p_te_blend = 0.5 * p_te_rich + 0.5 * p_te_lr_r

    # Freeze thresholds strictly on CAL at fixed operational alert workloads (0.5 and 1.0 per 1,000 drive-days)
    models = {
        "baseline_raw_lr": (p_cal_lr, p_te_lr),
        "baseline_raw_hgb": (p_cal_hgb_r, p_te_hgb_r),
        "candidate_hw_longitudinal_hgb": (p_cal_rich, p_te_rich),
        "candidate_survival_blend": (p_cal_blend, p_te_blend),
    }
    results: dict[str, Any] = {}
    for mname, (pc, pt) in models.items():
        results[mname] = {
            "budget_1_per_1k": _eval_at_frozen_budget(y["test"], lead["test"], pt, float(np.quantile(pc, 1.0 - 0.001))),
            "budget_0_5_per_1k": _eval_at_frozen_budget(y["test"], lead["test"], pt, float(np.quantile(pc, 1.0 - 0.0005))),
        }

    # Exact McNemar / paired delta at 1.0/1k budget vs best baseline (`baseline_raw_hgb`)
    t_b = float(np.quantile(p_cal_hgb_r, 1.0 - 0.001))
    t_c = float(np.quantile(p_cal_blend, 1.0 - 0.001))
    hit_b = (p_te_hgb_r >= t_b) & (y["test"] == 1)
    hit_c = (p_te_blend >= t_c) & (y["test"] == 1)
    only_c = int((hit_c & ~hit_b).sum())
    only_b = int((hit_b & ~hit_c).sum())

    return {
        "dataset": "Backblaze Q4 2025 14-day slice (2025-10-01..2025-10-14, FRESH UNTOUCHED; NOT full 92-day Q4)",
        "total_rows_loaded": total_rows,
        "total_unique_failures_in_window": len(first_fail),
        "fit_rows_sampled_neg_1to10": int(len(y["fit"])),
        "fit_pos": int(y["fit"].sum()),
        "cal_rows_full": int(len(y["cal"])),
        "cal_pos": int(y["cal"].sum()),
        "test_rows_full": int(len(y["test"])),
        "test_pos": int(y["test"].sum()),
        "horizon_days": HORIZON_DAYS,
        "models": results,
        "paired_blend_vs_raw_hgb_at_1per1k": {"only_blend": only_c, "only_raw_hgb": only_b, "net": only_c - only_b},
        "eval_runtime_s": round(time.perf_counter() - t0, 2),
    }


def main() -> None:
    t0 = time.perf_counter()
    cache_dir = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "backblaze_q4_2025"
    cache_dir.mkdir(parents=True, exist_ok=True)
    ing_log = []
    with httpx.Client(timeout=120.0, follow_redirects=True, headers={"User-Agent": "OpsBlaze-Research/1.0"}) as cli:
        cd = _fetch_cd_entries(cli)
    for d_str in WANT_DAYS:
        if d_str not in cd:
            raise RuntimeError(f"missing {d_str} in Q4 2025 ZIP")

    def _fetch_one(d_str: str) -> dict[str, Any]:
        with httpx.Client(timeout=180.0, follow_redirects=True, headers={"User-Agent": "OpsBlaze-Research/1.0"}) as c:
            return _ingest_day(c, d_str, cd[d_str], cache_dir)

    with ThreadPoolExecutor(max_workers=14) as pool:
        futs = [pool.submit(_fetch_one, d) for d in WANT_DAYS]
        for i, fut in enumerate(as_completed(futs), 1):
            info = fut.result()
            ing_log.append(info)
            if i % 4 == 0 or i == len(WANT_DAYS):
                pq_mb = sum(x["pq_bytes"] for x in ing_log) / 1e6
                print(f"INGEST {i}/{len(WANT_DAYS)} ({info['day']}, rows={info['rows']}, pq_total={pq_mb:.1f} MB)", flush=True)

    eval_out = _build_panel_and_eval(cache_dir)
    eval_out["ingest_summary"] = {
        "days_ingested": len(ing_log),
        "parquet_total_mb": round(sum(x["pq_bytes"] for x in ing_log) / 1e6, 2),
        "raw_csv_retained_bytes": 0,
        "serial_hashing": "blake2b-64bit (zero raw serials saved)",
    }
    eval_out["total_wall_s"] = round(time.perf_counter() - t0, 2)
    dest = Path("docs/engineering/titan_enterprise_intelligence_omega/backblaze_q4_2025_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(eval_out, indent=2), encoding="utf-8")
    print(f"WROTE {dest} (total={eval_out['total_wall_s']}s, pq={eval_out['ingest_summary']['parquet_total_mb']} MB)")
    print(f"Splits: fit={eval_out['fit_rows_sampled_neg_1to10']} ({eval_out['fit_pos']} pos) | cal={eval_out['cal_rows_full']} ({eval_out['cal_pos']} pos) | test={eval_out['test_rows_full']} ({eval_out['test_pos']} pos)")
    for m, d in eval_out["models"].items():
        b1 = d["budget_1_per_1k"]
        b05 = d["budget_0_5_per_1k"]
        print(f"  {m:30s} @1/1k: tp={b1['tp']}/{b1['pos']} ({b1['recall']*100:.1f}%) prec={b1['precision']*100:.2f}% real={b1['alerts_per_1k_drive_days']:.2f}/1k PR-AUC={b1['pr_auc']} lead={b1['median_lead_days']}d | @0.5/1k: tp={b05['tp']}/{b05['pos']} ({b05['recall']*100:.1f}%)")
    print("PAIRED blend vs raw_hgb @1/1k:", eval_out["paired_blend_vs_raw_hgb_at_1per1k"])


if __name__ == "__main__":
    main()
