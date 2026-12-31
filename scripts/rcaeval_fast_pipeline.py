"""Fast vectorized, multicore, Zstd-Parquet-cached RCAEval ingestion & LOEO evaluation pipeline.

Eliminates the bottlenecks identified when profiling RE1 (375), RE2 (270), and RE3 (90):
1. Keeps raw archives and derived Parquet caches strictly outside OneDrive sync folders
   (`OPSBLAZE_RCAEVAL_CACHE`, defaulting to `%LOCALAPPDATA%\\OpsBlazeCache\\rcaeval`).
2. Replaces pure-Python CSV splitting with C++ `pyarrow.csv.read_csv`.
3. Replaces pure-Python row loops over multi-million-row trace/log Parquet tables with
   vectorized C++ `pyarrow.compute` (RE2 regex, dictionary encoding, slicing) plus NumPy
   `bincount` / `argsort` / `searchsorted` / `quantile`.
4. Uses bounded multicore `ProcessPoolExecutor` with `use_threads=False` inside workers to
   prevent nested thread oversubscription across CPU cores.
5. Caches extracted per-(env, case, service) features in Zstd-compressed Parquet keyed by
   `source_sha256` and `PIPELINE_VERSION` so unchanged datasets are never re-parsed.

Zero hardcoded service names or dataset answers. Every incident (735 total), modality
(metrics, logs, traces), original label, and fault type is preserved verbatim.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import math
import os
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from ctypes import wintypes
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

PIPELINE_VERSION = "rcaeval-fast-v2"
CACHE_SUFFIX = "_v2"
ERROR_REGEX = (
    r"(?i)error|exception|failed|fatal|timeout|deadlock|refused|rollback|"
    r"unreachable|dropped|denied|corrupt|panic|unavailable|exhausted|overload|out of memory"
)
TMPL_REGEX = r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}|0x[0-9a-fA-F]+|[0-9]+(\.[0-9]+)?"


def resolve_rcaeval_cache() -> Path:
    """Return the RCAEval cache directory outside OneDrive sync folders."""
    env = os.environ.get("OPSBLAZE_RCAEVAL_CACHE")
    if env:
        return Path(env)
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        cand = Path(local_app) / "OpsBlazeCache" / "rcaeval"
        if "onedrive" not in str(cand).lower():
            return cand
    return Path.home() / ".opsblaze-cache" / "rcaeval"


def _service_from_col(col: str) -> str | None:
    if col in ("time", "timestamp", ""):
        return None
    return col.rsplit("_", 1)[0] if "_" in col else col


def _rss_mb() -> float:
    """Windows-native peak working-set / current RSS in MiB (zero psutil dependency)."""
    if os.name == "nt":
        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = _PMC()
        pmc.cb = ctypes.sizeof(pmc)
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        k32_pmi = getattr(kernel32, "K32GetProcessMemoryInfo", None)
        if k32_pmi is not None:
            k32_pmi.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
            k32_pmi.restype = wintypes.BOOL
            if k32_pmi(kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return round(pmc.PeakWorkingSetSize / (1024 * 1024), 2)
    return 0.0


def _sha256_file(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _metric_scores_and_features(
    pre_mat: np.ndarray,
    post_mat: np.ndarray,
    labels: list[tuple[str, str]],
) -> tuple[
    dict[str, float],  # simple_zscore
    dict[str, float],  # g10_sustained
    dict[str, float],  # g11_student_t
    dict[str, float],  # g12_effect
    dict[str, float],  # peer_innovation
    dict[str, np.ndarray],  # g13_rel (32,)
    dict[str, np.ndarray],  # g14_inv (188,)
    float,
]:
    """Extract all metric-based baselines + G13 relative + G14 invariant features in one pass."""
    t0 = time.perf_counter()
    from backend.investigator.domain_ranker import extract_invariant_component_features
    from scripts.genesis13_enterprise_model import metric_evidence
    from scripts.genesis13_transfer import features as g13_rel_features

    g13_f = g13_rel_features(pre_mat, post_mat, labels)
    windows: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}
    st: dict[str, float] = {}
    eff: dict[str, float] = {}
    # Vectorized finite masking column-by-column only for valid columns.
    for col_k, (svc, kpi) in enumerate(labels):
        x = pre_mat[:, col_k]
        y = post_mat[:, col_k]
        x = x[np.isfinite(x)]
        y = y[np.isfinite(y)]
        if len(x) < 5 or len(y) < 2:
            continue
        windows[(svc, kpi)] = (x, y)
        if len(x) < 10 or len(y) < 5:
            continue
        q25, mid, q75 = np.quantile(x, [0.25, 0.5, 0.75])
        mad = float(np.median(np.abs(x - mid))) * 1.4826
        scale = max(float(q75 - q25), mad, 0.05 * float(np.quantile(np.abs(x), 0.75)), 1e-6)
        z = (y - float(mid)) / scale
        delta = float(np.median(z))
        for _ in range(5):
            w = 5.0 / (4.0 + (z - delta) ** 2)
            den = float(np.sum(w))
            if den <= 1e-9:
                break
            delta = float(np.sum(w * z) / den)
        llr = 5.0 * float(np.sum(np.log1p(z * z / 4.0) - np.log1p((z - delta) ** 2 / 4.0)))
        glr = math.sqrt(max(0.0, llr))
        ef = abs(delta) * math.sqrt(float(np.mean(np.abs(z) >= 2.0)))
        if glr > st.get(svc, -1.0):
            st[svc] = glr
        if ef > eff.get(svc, -1.0):
            eff[svc] = ef
    svcs, zscore, g10 = metric_evidence(windows)
    peer = {s: svcs[s].metric for s in svcs}
    inv_f = extract_invariant_component_features(windows)
    return zscore, g10, st, eff, peer, g13_f, inv_f, time.perf_counter() - t0


def _vec_trace_summary(path: Path, onset: float, svc_set: set[str]) -> tuple[dict[str, float], dict[str, float], dict[str, float], float, int]:
    """Zero-Python-row-loop PyArrow + NumPy vectorized trace raw/self latency & error contrasts.

    Computes child-subtracted `self_duration = max(0, duration - sum(direct_child_durations))`
    entirely in C++/NumPy via `pc.index_in` + `np.bincount` to remove downstream latency
    contamination from callers without building Python span trees.
    """
    t0 = time.perf_counter()
    pf = pq.ParquetFile(path)
    cols = ["serviceName", "startTime", "duration", "statusCode"]
    avail_cols = set(pf.schema.names)
    if not set(cols).issubset(avail_cols):
        return {}, {}, {}, time.perf_counter() - t0, 0
    has_span_ids = {"spanID", "parentSpanID"}.issubset(avail_cols)
    read_cols = [*cols, "spanID", "parentSpanID"] if has_span_ids else cols
    tbl = pq.read_table(path, columns=read_cols, use_threads=False)
    n_rows = tbl.num_rows
    if n_rows == 0:
        return {}, {}, {}, time.perf_counter() - t0, 0
    svc_dict = pc.dictionary_encode(tbl["serviceName"].combine_chunks())
    dict_vals = svc_dict.dictionary.to_pylist()
    codes = svc_dict.indices.to_numpy(zero_copy_only=False)
    st = tbl["startTime"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    du = tbl["duration"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    cd = tbl["statusCode"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    self_du = du
    if has_span_ids:
        sp_col = tbl["spanID"].combine_chunks()
        pp_col = tbl["parentSpanID"].combine_chunks()
        sp_d = pc.dictionary_encode(sp_col)
        n_sp = len(sp_d.dictionary)
        p_idx = pc.index_in(pp_col, value_set=sp_d.dictionary).to_numpy(zero_copy_only=False)
        s_idx = sp_d.indices.to_numpy(zero_copy_only=False)
        del sp_col, pp_col, sp_d
        ok_ch = np.isfinite(du) & (du >= 0.0) & (p_idx >= 0)
        if np.any(ok_ch):
            ch_sum = np.bincount(p_idx[ok_ch].astype(np.int64, copy=False), weights=du[ok_ch], minlength=n_sp)
            del ok_ch, p_idx
            self_du = np.maximum(0.0, du - ch_sum[np.clip(s_idx, 0, max(len(ch_sum) - 1, 0))])
            del ch_sum, s_idx
        else:
            del ok_ch, p_idx, s_idx
    del tbl
    ok = np.isfinite(st) & np.isfinite(du) & (du >= 0.0) & (codes >= 0)
    if not np.any(ok):
        return {}, {}, {}, time.perf_counter() - t0, n_rows
    keep_lut = np.array([isinstance(v, str) and v in svc_set for v in dict_vals], dtype=bool)
    ok &= keep_lut[np.clip(codes, 0, max(len(dict_vals) - 1, 0))]
    if not np.any(ok):
        return {}, {}, {}, time.perf_counter() - t0, n_rows
    codes = codes[ok].astype(np.int32)
    post = (st[ok] >= onset * 1e6).astype(np.int32)
    ldu = np.log1p(du[ok] / 1000.0)
    lsdu = np.log1p(self_du[ok] / 1000.0)
    cd_ok = cd[ok]
    err = (np.isfinite(cd_ok) & (((cd_ok >= 400) & (cd_ok < 600)) | ((cd_ok >= 1) & (cd_ok < 17)))).astype(np.int64)
    n_s = len(dict_vals)
    key = codes * 2 + post
    n_cnt = np.bincount(key, minlength=n_s * 2)
    e_cnt = np.bincount(key, weights=err, minlength=n_s * 2)
    order = np.argsort(key, kind="mergesort")
    key_s = key[order]
    ldu_s = ldu[order]
    lsdu_s = lsdu[order]
    bounds = np.searchsorted(key_s, np.arange(n_s * 2 + 1))
    lat_z: dict[str, float] = {}
    self_lat_z: dict[str, float] = {}
    err_z: dict[str, float] = {}
    for si, name in enumerate(dict_vals):
        if not keep_lut[si]:
            continue
        a0, b0 = int(bounds[si * 2]), int(bounds[si * 2 + 1])
        a1, b1 = int(bounds[si * 2 + 1]), int(bounds[si * 2 + 2])
        if b0 - a0 >= 5 and b1 - a1 >= 5:
            x = ldu_s[a0:b0]
            y = ldu_s[a1:b1]
            lat_z[name] = max(0.0, float((np.quantile(y, 0.95) - np.quantile(x, 0.95)) / max(0.1, float(np.std(x)))))
            xs = lsdu_s[a0:b0]
            ys = lsdu_s[a1:b1]
            self_lat_z[name] = max(0.0, float((np.quantile(ys, 0.95) - np.quantile(xs, 0.95)) / max(0.1, float(np.std(xs)))))
        n0, n1 = int(n_cnt[si * 2]), int(n_cnt[si * 2 + 1])
        if n0 >= 5 and n1 >= 5:
            pe_c, qe_c = float(e_cnt[si * 2]), float(e_cnt[si * 2 + 1])
            p_ = (pe_c + 0.5) / (n0 + 1.0)
            q_ = (qe_c + 0.5) / (n1 + 1.0)
            err_z[name] = max(0.0, (q_ - p_) / math.sqrt(p_ * (1.0 - p_) / n0 + q_ * (1.0 - q_) / n1))
    return lat_z, self_lat_z, err_z, time.perf_counter() - t0, n_rows


def _vec_log_summary(path: Path, onset: float, svc_set: set[str]) -> tuple[dict[str, float], dict[str, float], float, int]:
    """Zero-Python-row-loop PyArrow C++ RE2 regex error-rate & unseen-template novelty."""
    t0 = time.perf_counter()
    pf = pq.ParquetFile(path)
    lcols = pf.schema.names
    t_col = "timestamp" if "timestamp" in lcols else lcols[0]
    s_col = "container_name" if "container_name" in lcols else ("service" if "service" in lcols else lcols[1])
    m_col = "message" if "message" in lcols else lcols[-1]
    tbl = pq.read_table(path, columns=[t_col, s_col, m_col], use_threads=False)
    n_rows = tbl.num_rows
    if n_rows == 0:
        return {}, {}, time.perf_counter() - t0, 0

    svc_arr = tbl[s_col].combine_chunks()
    svc_dict = pc.dictionary_encode(svc_arr)
    dict_vals = svc_dict.dictionary.to_pylist()
    keep_lut = np.array([isinstance(v, str) and v in svc_set for v in dict_vals], dtype=bool)
    if not np.any(keep_lut):
        return {}, {}, time.perf_counter() - t0, n_rows
    sc = svc_dict.indices.to_numpy(zero_copy_only=False)
    in_svc = (sc >= 0) & keep_lut[np.clip(sc, 0, max(len(dict_vals) - 1, 0))]
    if not np.any(in_svc):
        return {}, {}, time.perf_counter() - t0, n_rows
    # Filter BEFORE running regex so irrelevant container logs cost zero regex cycles!
    mask_pa = pa.array(in_svc)
    ts_col = pc.filter(tbl[t_col].combine_chunks(), mask_pa)
    sc_f = sc[in_svc].astype(np.int64)
    msgs_raw = pc.filter(tbl[m_col].combine_chunks(), mask_pa)
    if pa.types.is_string(msgs_raw.type) or pa.types.is_large_string(msgs_raw.type):
        msgs_s = msgs_raw
    else:
        msgs_s = pc.cast(msgs_raw, pa.string())
    if pa.types.is_integer(ts_col.type) or pa.types.is_floating(ts_col.type):
        ts_np = ts_col.to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    else:
        ts_np = pc.cast(ts_col, pa.float64()).to_numpy(zero_copy_only=False)
    finite_ts = np.isfinite(ts_np)
    if not np.any(finite_ts):
        return {}, {}, time.perf_counter() - t0, n_rows
    if float(np.nanmax(ts_np)) > 1e12:
        ts_np = ts_np / 1000.0
    post = (ts_np >= onset).astype(np.int64)
    is_err = pc.fill_null(pc.match_substring_regex(msgs_s, ERROR_REGEX), False).to_numpy(zero_copy_only=False).astype(np.int64)
    # Run template regex ONLY on the unique dictionary of truncated messages (huge speedup on repetitive logs!).
    short_m = pc.utf8_slice_codeunits(pc.fill_null(msgs_s, ""), 0, 160)
    raw_d = pc.dictionary_encode(short_m)
    raw_dict_clean = pc.replace_substring_regex(raw_d.dictionary, TMPL_REGEX, "#")
    tmpl_d = pc.dictionary_encode(raw_dict_clean)
    raw_to_tmpl = tmpl_d.indices.to_numpy(zero_copy_only=False).astype(np.int64)
    tc = raw_to_tmpl[raw_d.indices.to_numpy(zero_copy_only=False)]
    n_s = len(dict_vals)
    n_t = max(1, len(tmpl_d.dictionary))
    pre_m = finite_ts & (post == 0)
    post_m = finite_ts & (post == 1)
    # Pack (service_code, template_code) into int64.
    stride = n_t + 1
    pre_keys = np.unique(sc_f[pre_m] * stride + tc[pre_m]) if np.any(pre_m) else np.empty(0, dtype=np.int64)
    post_keys = sc_f[post_m] * stride + tc[post_m] if np.any(post_m) else np.empty(0, dtype=np.int64)
    unseen_post = ~np.isin(post_keys, pre_keys) if len(post_keys) else np.empty(0, dtype=bool)
    unseen_cnt = np.bincount(sc_f[post_m][unseen_post], minlength=n_s) if np.any(unseen_post) else np.zeros(n_s, dtype=np.int64)
    n_pre = np.bincount(sc_f[pre_m], minlength=n_s)
    n_post = np.bincount(sc_f[post_m], minlength=n_s)
    e_pre = np.bincount(sc_f[pre_m], weights=is_err[pre_m], minlength=n_s)
    e_post = np.bincount(sc_f[post_m], weights=is_err[post_m], minlength=n_s)
    err_z: dict[str, float] = {}
    nov: dict[str, float] = {}
    for si, name in enumerate(dict_vals):
        if not keep_lut[si]:
            continue
        np_c = int(n_post[si])
        if np_c >= 5:
            u = int(unseen_cnt[si])
            nov[name] = (u / np_c) * math.log1p(u)
        n0 = int(n_pre[si])
        if n0 >= 5 and np_c >= 5:
            p_ = (float(e_pre[si]) + 0.5) / (n0 + 1.0)
            q_ = (float(e_post[si]) + 0.5) / (np_c + 1.0)
            err_z[name] = max(0.0, (q_ - p_) / math.sqrt(p_ * (1.0 - p_) / n0 + q_ * (1.0 - q_) / np_c))
    return err_z, nov, time.perf_counter() - t0, n_rows


def _pack_rows(
    env: str,
    case_id: str,
    truth: str,
    fault: str,
    has_log: bool,
    has_trace: bool,
    z: dict[str, float],
    g10: dict[str, float],
    st: dict[str, float],
    eff: dict[str, float],
    peer: dict[str, float],
    log_ez: dict[str, float],
    log_nov: dict[str, float],
    tr_lz: dict[str, float],
    tr_self_lz: dict[str, float],
    tr_ez: dict[str, float],
    g13_f: dict[str, np.ndarray],
    inv_f: dict[str, np.ndarray],
) -> list[dict[str, Any]]:
    svcs = sorted(set(z) | set(g10) | set(st) | set(eff) | set(peer) | set(g13_f) | set(inv_f))
    rows = []
    for s in svcs:
        gf = g13_f.get(s)
        iv = inv_f.get(s)
        rows.append({
            "env": env,
            "case_id": case_id,
            "service": s,
            "truth": truth,
            "fault": fault,
            "has_log": has_log,
            "has_trace": has_trace,
            "simple_zscore": float(z.get(s, 0.0)),
            "g10_sustained": float(g10.get(s, 0.0)),
            "g11_student_t": float(st.get(s, 0.0)),
            "g12_effect": float(eff.get(s, 0.0)),
            "peer_innovation": float(peer.get(s, 0.0)),
            "log_err_z": float(log_ez.get(s, 0.0)),
            "log_novel": float(log_nov.get(s, 0.0)),
            "tr_lat_z": float(tr_lz.get(s, 0.0)),
            "tr_self_lat_z": float(tr_self_lz.get(s, 0.0)),
            "tr_err_z": float(tr_ez.get(s, 0.0)),
            "has_g13": gf is not None,
            "g13_feat": gf.astype(np.float32).tolist() if gf is not None else [],
            "has_inv": iv is not None,
            "inv_feat": iv.astype(np.float32).tolist() if iv is not None else [],
        })
    return rows


def _worker_re1_shard(args: tuple[str, str, list[tuple[str, str]]]) -> dict[str, Any]:
    """Process a shard of cases inside one RE1 zip using C++ `pyarrow.csv`."""
    zip_str, env, items = args
    zp = Path(zip_str)
    rows: list[dict[str, Any]] = []
    t_decomp = 0.0
    t_parse = 0.0
    t_feat = 0.0
    with zipfile.ZipFile(zp, "r") as zf:
        for case_dir, csv_name in items:
            parts = case_dir.split("/")
            truth, fault = parts[-2].rsplit("_", 1)
            td0 = time.perf_counter()
            onset = float(zf.read(f"{case_dir}/inject_time.txt"))
            raw = zf.read(csv_name)
            t_decomp += time.perf_counter() - td0
            tp0 = time.perf_counter()
            tbl = pacsv.read_csv(
                io.BytesIO(raw),
                convert_options=pacsv.ConvertOptions(strings_can_be_null=True, null_values=["", "NaN", "nan", "null", "None"]),
            )
            cols = tbl.column_names
            if "time" not in cols:
                continue
            ti = cols.index("time")
            ts = tbl.column(ti).to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            valid_idx = []
            labels = []
            for j, h in enumerate(cols):
                if j == ti:
                    continue
                svc = _service_from_col(h)
                if svc:
                    valid_idx.append(j)
                    labels.append((svc, h.rsplit("_", 1)[-1]))
            mat = np.column_stack([
                pc.cast(tbl.column(j), pa.float64(), safe=False).to_numpy(zero_copy_only=False)
                for j in valid_idx
            ])
            t_parse += time.perf_counter() - tp0
            pre_m = np.isfinite(ts) & (ts < onset)
            post_m = np.isfinite(ts) & (ts >= onset)
            if int(pre_m.sum()) < 10 or int(post_m.sum()) < 5:
                continue
            z, g10, st, eff, peer, g13_f, inv_f, tf = _metric_scores_and_features(mat[pre_m], mat[post_m], labels)
            t_feat += tf
            rows.extend(_pack_rows(env, case_dir, truth, fault, False, False, z, g10, st, eff, peer, {}, {}, {}, {}, {}, g13_f, inv_f))
    return {"rows": rows, "t_decomp": t_decomp, "t_parse": t_parse, "t_feat": t_feat, "worker_rss_mb": _rss_mb()}


def _worker_parquet_shard(args: tuple[str, str, list[tuple[int, str]]]) -> dict[str, Any]:
    """Process a shard of RE2/RE3 case folders with vectorized PyArrow traces + logs."""
    root_str, env_prefix, items = args
    root = Path(root_str)
    rows: list[dict[str, Any]] = []
    t_metrics = 0.0
    t_logs = 0.0
    t_traces = 0.0
    log_rows = 0
    trace_rows = 0
    for idx, folder in items:
        p = root / str(idx)
        onset = float((p / "inject_time.txt").read_text(encoding="utf-8"))
        tm0 = time.perf_counter()
        tbl = pq.read_table(p / "metrics.parquet", use_threads=False)
        cols = tbl.column_names
        ti = cols.index("time") if "time" in cols else cols.index("timestamp")
        ts = tbl.column(ti).to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
        valid_idx = []
        labels = []
        for j, h in enumerate(cols):
            if j == ti or "_" not in h:
                continue
            svc = _service_from_col(h)
            if svc:
                valid_idx.append(j)
                labels.append((svc, h.rsplit("_", 1)[-1]))
        mat = np.column_stack([
            pc.cast(tbl.column(j), pa.float64(), safe=False).to_numpy(zero_copy_only=False)
            for j in valid_idx
        ])
        pre_m = np.isfinite(ts) & (ts < onset)
        post_m = np.isfinite(ts) & (ts >= onset)
        z, g10, st, eff, peer, g13_f, inv_f, _ = _metric_scores_and_features(mat[pre_m], mat[post_m], labels)
        t_metrics += time.perf_counter() - tm0
        svc_set = set(z) | set(g10) | set(st) | set(eff) | set(peer)
        lg_path = p / "logs.parquet"
        tr_path = p / "traces.parquet"
        has_log = lg_path.exists()
        has_trace = tr_path.exists()
        log_ez, log_nov = {}, {}
        tr_lz, tr_self_lz, tr_ez = {}, {}, {}
        if has_log:
            log_ez, log_nov, tl, n_lr = _vec_log_summary(lg_path, onset, svc_set)
            t_logs += tl
            log_rows += n_lr
        if has_trace:
            tr_lz, tr_self_lz, tr_ez, tt, n_tr = _vec_trace_summary(tr_path, onset, svc_set)
            t_traces += tt
            trace_rows += n_tr
        parts = folder.split("_")
        env = parts[0]
        truth, fault = parts[1], parts[2]
        rows.extend(_pack_rows(env, folder, truth, fault, has_log, has_trace, z, g10, st, eff, peer, log_ez, log_nov, tr_lz, tr_self_lz, tr_ez, g13_f, inv_f))
    return {
        "rows": rows,
        "t_metrics": t_metrics,
        "t_logs": t_logs,
        "t_traces": t_traces,
        "log_rows": log_rows,
        "trace_rows": trace_rows,
        "worker_rss_mb": _rss_mb(),
    }


def _rows_to_parquet(rows: list[dict[str, Any]], out_path: Path, source_sha: str) -> None:
    schema = pa.schema([
        ("env", pa.string()),
        ("case_id", pa.string()),
        ("service", pa.string()),
        ("truth", pa.string()),
        ("fault", pa.string()),
        ("has_log", pa.bool_()),
        ("has_trace", pa.bool_()),
        ("simple_zscore", pa.float32()),
        ("g10_sustained", pa.float32()),
        ("g11_student_t", pa.float32()),
        ("g12_effect", pa.float32()),
        ("peer_innovation", pa.float32()),
        ("log_err_z", pa.float32()),
        ("log_novel", pa.float32()),
        ("tr_lat_z", pa.float32()),
        ("tr_self_lat_z", pa.float32()),
        ("tr_err_z", pa.float32()),
        ("has_g13", pa.bool_()),
        ("g13_feat", pa.list_(pa.float32())),
        ("has_inv", pa.bool_()),
        ("inv_feat", pa.list_(pa.float32())),
    ], metadata={b"source_sha256": source_sha.encode("utf-8"), b"pipeline_version": PIPELINE_VERSION.encode("utf-8")})
    tbl = pa.Table.from_pylist(rows, schema=schema)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".parquet.tmp")
    pq.write_table(tbl, tmp, compression="zstd", compression_level=6)
    tmp.replace(out_path)


def _try_load_cached(path: Path, source_sha: str) -> pa.Table | None:
    if not path.exists():
        return None
    pf = pq.ParquetFile(path)
    meta = pf.schema_arrow.metadata or {}
    if meta.get(b"source_sha256", b"").decode("utf-8") == source_sha and meta.get(b"pipeline_version", b"").decode("utf-8") == PIPELINE_VERSION:
        return pq.read_table(path)
    return None


def build_or_load_re1(cache_root: Path, workers: int) -> tuple[pa.Table, dict[str, Any]]:
    re1_dir = cache_root / "re1"
    zips = [(env, re1_dir / f"RE1-{env}.zip") for env in ("OB", "SS", "TT")]
    h = hashlib.sha256()
    for env, zp in zips:
        h.update(f"{env}:{_sha256_file(zp)}".encode())
    source_sha = h.hexdigest()
    feat_path = cache_root / "features" / f"re1{CACHE_SUFFIX}.parquet"
    t0 = time.perf_counter()
    cached = _try_load_cached(feat_path, source_sha)
    if cached is not None:
        return cached, {"cache_hit": True, "wall_s": round(time.perf_counter() - t0, 3), "cache_mb": round(feat_path.stat().st_size / 1024**2, 2), "rows": cached.num_rows}

    shards = []
    for env, zp in zips:
        with zipfile.ZipFile(zp, "r") as zf:
            by_dir: dict[str, str] = {}
            for name in sorted(zf.namelist()):
                if name.endswith(("/data.csv", "/simple_data.csv")):
                    d = name.rsplit("/", 1)[0]
                    if d not in by_dir or name.endswith("/data.csv"):
                        by_dir[d] = name
            items = [(d, by_dir[d]) for d in sorted(by_dir) if f"{d}/inject_time.txt" in zf.namelist()]
        # Split each zip across ~2-3 workers for balanced throughput.
        step = max(1, math.ceil(len(items) / max(1, workers // 2)))
        for s in range(0, len(items), step):
            shards.append((str(zp), f"re1{env.lower()}", items[s : s + step]))

    all_rows: list[dict[str, Any]] = []
    prof = {"t_decomp": 0.0, "t_parse": 0.0, "t_feat": 0.0, "max_worker_rss_mb": 0.0}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for res in pool.map(_worker_re1_shard, shards):
            all_rows.extend(res["rows"])
            prof["t_decomp"] += res["t_decomp"]
            prof["t_parse"] += res["t_parse"]
            prof["t_feat"] += res["t_feat"]
            prof["max_worker_rss_mb"] = max(prof["max_worker_rss_mb"], res["worker_rss_mb"])
    _rows_to_parquet(all_rows, feat_path, source_sha)
    wall = time.perf_counter() - t0
    return pq.read_table(feat_path), {
        "cache_hit": False,
        "wall_s": round(wall, 3),
        "workers": workers,
        "cache_mb": round(feat_path.stat().st_size / 1024**2, 2),
        "rows": len(all_rows),
        "stage_cpu_s_sum": {k: round(v, 2) for k, v in prof.items() if k != "max_worker_rss_mb"},
        "max_worker_rss_mb": prof["max_worker_rss_mb"],
    }


def build_or_load_parquet_ds(cache_root: Path, ds_name: str, workers: int) -> tuple[pa.Table, dict[str, Any]]:
    ds_dir = cache_root / ds_name
    roster_sha = _sha256_file(ds_dir / "roster.json")
    feat_path = cache_root / "features" / f"{ds_name}{CACHE_SUFFIX}.parquet"
    t0 = time.perf_counter()
    cached = _try_load_cached(feat_path, roster_sha)
    if cached is not None:
        return cached, {"cache_hit": True, "wall_s": round(time.perf_counter() - t0, 3), "cache_mb": round(feat_path.stat().st_size / 1024**2, 2), "rows": cached.num_rows}

    hashes = json.loads((ds_dir / "roster.json").read_text(encoding="utf-8"))
    folders = sorted({rel.split("/")[0] for rel in hashes})
    items = list(enumerate(folders))
    # Sort largest folders first via greedy size-balanced shard packing for zero stragglers!
    sized = []
    for idx, folder in items:
        p = ds_dir / str(idx)
        sz = sum(f.stat().st_size for f in p.glob("*.parquet"))
        sized.append((sz, idx, folder))
    sized.sort(reverse=True)
    buckets: list[list[tuple[int, str]]] = [[] for _ in range(workers)]
    loads = [0] * workers
    for sz, idx, folder in sized:
        bi = loads.index(min(loads))
        buckets[bi].append((idx, folder))
        loads[bi] += sz
    shards = [(str(ds_dir), ds_name, b) for b in buckets if b]

    all_rows: list[dict[str, Any]] = []
    prof = {"t_metrics": 0.0, "t_logs": 0.0, "t_traces": 0.0, "log_rows": 0, "trace_rows": 0, "max_worker_rss_mb": 0.0}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for res in pool.map(_worker_parquet_shard, shards):
            all_rows.extend(res["rows"])
            for k in ("t_metrics", "t_logs", "t_traces", "log_rows", "trace_rows"):
                prof[k] += res[k]
            prof["max_worker_rss_mb"] = max(prof["max_worker_rss_mb"], res["worker_rss_mb"])
    _rows_to_parquet(all_rows, feat_path, roster_sha)
    wall = time.perf_counter() - t0
    return pq.read_table(feat_path), {
        "cache_hit": False,
        "wall_s": round(wall, 3),
        "workers": workers,
        "cache_mb": round(feat_path.stat().st_size / 1024**2, 2),
        "rows": len(all_rows),
        "log_rows_processed": prof["log_rows"],
        "trace_rows_processed": prof["trace_rows"],
        "stage_cpu_s_sum": {k: round(prof[k], 2) for k in ("t_metrics", "t_logs", "t_traces")},
        "max_worker_rss_mb": prof["max_worker_rss_mb"],
    }


def _evaluate_cached_table(tbl: pa.Table, envs: tuple[str, ...], *, include_mm: bool) -> dict[str, Any]:
    from backend.investigator.domain_ranker import fit_plackett_luce
    from scripts.genesis13_enterprise_model import grade
    from scripts.genesis13_transfer import fit as g13_rel_fit

    # Group rows into incident objects in one linear scan.
    by_case: dict[tuple[str, str], dict[str, Any]] = {}
    cols = tbl.to_pydict()
    n = tbl.num_rows
    for i in range(n):
        env = cols["env"][i]
        cid = cols["case_id"][i]
        key = (env, cid)
        if key not in by_case:
            by_case[key] = {
                "env": env, "truth": cols["truth"][i], "fault": cols["fault"][i],
                "has_log": cols["has_log"][i], "has_trace": cols["has_trace"][i],
                "svcs": [], "z": {}, "g10": {}, "st": {}, "eff": {}, "peer": {},
                "log_ez": {}, "log_nov": {}, "tr_lz": {}, "tr_ez": {},
                "g13_f": {}, "inv_f": {},
            }
        it = by_case[key]
        s = cols["service"][i]
        it["svcs"].append(s)
        for k in ("simple_zscore", "g10_sustained", "g11_student_t", "g12_effect", "peer_innovation", "log_err_z", "log_novel", "tr_lat_z", "tr_err_z"):
            dst = {"simple_zscore": "z", "g10_sustained": "g10", "g11_student_t": "st", "g12_effect": "eff", "peer_innovation": "peer", "log_err_z": "log_ez", "log_novel": "log_nov", "tr_lat_z": "tr_lz", "tr_err_z": "tr_ez"}[k]
            it[dst][s] = float(cols[k][i])
        if cols["has_g13"][i]:
            it["g13_f"][s] = np.asarray(cols["g13_feat"][i], dtype=np.float64)
        if cols["has_inv"][i]:
            it["inv_f"][s] = np.asarray(cols["inv_feat"][i], dtype=np.float64)

    grouped: dict[str, list[dict[str, Any]]] = {e: [] for e in envs}
    for it in by_case.values():
        if it["env"] in grouped:
            it["svcs"].sort()
            grouped[it["env"]].append(it)

    systems: dict[str, Any] = {}
    for target in envs:
        tr_g13 = [(x["g13_f"], x["truth"], x["fault"]) for e, xs in grouped.items() if e != target for x in xs if x["g13_f"]]
        et_g13 = g13_rel_fit(tr_g13, None)
        tr_pl = [(x["inv_f"], x["truth"]) for e, xs in grouped.items() if e != target for x in xs if x["inv_f"]]
        pl_inv = fit_plackett_luce(tr_pl)
        orders: dict[str, list[list[str]]] = defaultdict(list)
        by_fault: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        truths: list[str] = []
        for x in grouped[target]:
            svcs = x["svcs"]

            def _ord(score_map: dict[str, float], _svcs: list[str] = svcs) -> list[str]:
                return sorted(_svcs, key=lambda svc: (-score_map.get(svc, 0.0), svc))

            g13_sc = {}
            if x["g13_f"]:
                names = sorted(x["g13_f"])
                probs = et_g13.predict_proba(np.stack([x["g13_f"][s] for s in names]))[:, 1]
                g13_sc = dict(zip(names, probs.tolist(), strict=True))
            preds = {
                "simple_zscore": _ord(x["z"]),
                "g10_sustained": _ord(x["g10"]),
                "g11_student_t": _ord(x["st"]),
                "g12_effect": _ord(x["eff"]),
                "peer_innovation": _ord(x["peer"]),
                "g13_et_rel_loeo": sorted(x["g13_f"], key=lambda s: (-g13_sc.get(s, 0.0), s)) if x["g13_f"] else [],
                "g14_pl_inv_loeo": pl_inv.score_incident(x["inv_f"]) if x["inv_f"] else [],
            }
            if include_mm:
                mm_eff = {
                    s: math.asinh(x["eff"].get(s, 0.0))
                    + 0.35 * math.asinh(x["tr_lz"].get(s, 0.0))
                    + 0.35 * math.asinh(max(x["tr_ez"].get(s, 0.0), x["log_ez"].get(s, 0.0)))
                    + 0.25 * x["log_nov"].get(s, 0.0)
                    for s in svcs
                }
                preds["mm_effect_light"] = _ord(mm_eff)
            truths.append(x["truth"])
            by_fault[x["fault"]]["n"] += 1
            for m, o in preds.items():
                orders[m].append(o)
                by_fault[x["fault"]][m] += int(o[:1] == [x["truth"]])
        systems[target] = {
            "n": len(truths),
            "n_logs": sum(x["has_log"] for x in grouped[target]),
            "n_traces": sum(x["has_trace"] for x in grouped[target]),
            "pl_ridge": pl_inv.ridge,
            "metrics": {m: grade(ords, truths) for m, ords in orders.items()},
            "by_fault": {f: dict(v) for f, v in sorted(by_fault.items())},
        }
    total_n = sum(systems[e]["n"] for e in envs)
    combined = {
        m: {
            "n": total_n,
            "top1": sum(systems[e]["metrics"][m]["top1"] for e in envs),
            "top3": sum(systems[e]["metrics"][m]["top3"] for e in envs),
            "mrr": round(sum(systems[e]["metrics"][m]["mrr"] for e in envs) / len(envs), 5),
        }
        for m in systems[envs[0]]["metrics"]
    }
    return {"systems": systems, "combined": combined}


def main() -> None:
    cache_root = resolve_rcaeval_cache()
    workers = min(8, max(2, (os.cpu_count() or 4) // 2))
    print(f"RCAEval fast cache root: {cache_root} (outside OneDrive={('onedrive' not in str(cache_root).lower())}, workers={workers}, cpus={os.cpu_count()})", flush=True)
    t_all = time.perf_counter()

    re1_tbl, p1 = build_or_load_re1(cache_root, workers)
    print("RE1 ingest:", p1, flush=True)
    re2_tbl, p2 = build_or_load_parquet_ds(cache_root, "re2", workers)
    print("RE2 ingest:", p2, flush=True)
    re3_tbl, p3 = build_or_load_parquet_ds(cache_root, "re3", workers)
    print("RE3 ingest:", p3, flush=True)

    # Verify warm cache reload time explicitly on first run!
    tw = time.perf_counter()
    for nm in ("re1", "re2", "re3"):
        pq.read_table(cache_root / "features" / f"{nm}{CACHE_SUFFIX}.parquet")
    warm_reload_s = round(time.perf_counter() - tw, 3)

    te = time.perf_counter()
    ev_re1 = _evaluate_cached_table(re1_tbl, ("re1ob", "re1ss", "re1tt"), include_mm=False)
    ev_re2 = _evaluate_cached_table(re2_tbl, ("re2ob", "re2ss", "re2tt"), include_mm=True)
    ev_re3 = _evaluate_cached_table(re3_tbl, ("re3ob", "re3ss", "re3tt"), include_mm=True)
    eval_s = round(time.perf_counter() - te, 3)

    profile = {
        "pipeline_version": PIPELINE_VERSION,
        "cache_root": str(cache_root),
        "outside_onedrive": "onedrive" not in str(cache_root).lower(),
        "cpu_count": os.cpu_count(),
        "workers": workers,
        "re1_ingest": p1,
        "re2_ingest": p2,
        "re3_ingest": p3,
        "warm_all_735_parquet_reload_s": warm_reload_s,
        "loeo_eval_all_735_s": eval_s,
        "total_wall_s": round(time.perf_counter() - t_all, 3),
        "parent_peak_rss_mb": _rss_mb(),
    }
    doc = Path("docs/engineering/genesis_xiv")
    doc.mkdir(parents=True, exist_ok=True)
    re2_out = {
        "source": "phamquiluan/RCAEval (RE2 untouched multimodal)",
        "revision": "8b6c06a7a15bcecdbf70b611a13b789c5925dc17",
        "exposure": "FIRST_LOOK_GENESIS_XIV",
        "promotion_eligible": False,
        "pipeline": PIPELINE_VERSION,
        "note": "Vectorized PyArrow RE2 log/trace contrasts + Zstd Parquet feature cache. LOEO learned rankers trained strictly on the other two RE2 environments.",
        **ev_re2,
    }
    (doc / "re2_loeo_results.json").write_text(json.dumps(re2_out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (doc / "rcaeval_perf_profile.json").write_text(json.dumps({**profile, "re1_combined": ev_re1["combined"], "re3_combined": ev_re3["combined"]}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("WARM RELOAD (735 cases):", warm_reload_s, "s | LOEO EVAL (735 cases):", eval_s, "s | TOTAL:", profile["total_wall_s"], "s", flush=True)
    print("RE1 (375):", {k: f"{v['top1']}/{v['n']} ({v['mrr']:.3f})" for k, v in ev_re1["combined"].items()}, flush=True)
    print("RE2 (270):", {k: f"{v['top1']}/{v['n']} ({v['mrr']:.3f})" for k, v in ev_re2["combined"].items()}, flush=True)
    print("RE3 (90):", {k: f"{v['top1']}/{v['n']} ({v['mrr']:.3f})" for k, v in ev_re3["combined"].items()}, flush=True)


if __name__ == "__main__":
    main()
