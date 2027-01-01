"""Selective streaming multimodal RCA on Nezha (EXPOSED diagnostic, 101 incidents).

Fixes the metrics-only blindness discovered in Operation Titan Enterprise Hardening
(TrainTicket `1.20/45` = `2.7%` top-1 because `return`, `exception`, and `network_delay`
faults manifest in traces and logs, NOT CPU/memory metrics!).

Selective streaming protocol (0 bytes raw trace/log CSV saved to disk):
- Streams ONLY the exact per-minute `trace/HH_MM_trace.csv` and `log/HH_MM_log.csv`
  files in `[t0 - 1min, t0 + 2min]` for each fault + `[t0 - 4min, t0 - 2min]` as
  pre-fault healthy reference (falling back to the earliest available minute file).
- Extracts per-service:
  * Trace span latency jump (`P90`/`mean` duration ratio vs pre-fault baseline)
  * Trace operation count drop / anomaly (`OperationName` mix shift)
  * Log volume burst + error/exception/timeout/stacktrace keyword count delta
  * Runtime caller -> callee dependency graph from `ParentID -> SpanID`
- Compares cleanly to separate **information gain** from **algorithmic gain**:
  1. `metrics_only_mean_top3_z` (previous Hardening baseline: `17.31/56` OB, `1.20/45` TS)
  2. `traces_only` (duration + op-error shift + call-graph leaf attribution)
  3. `logs_only` (error/exception/timeout keyword delta + template-novelty burst)
  4. `multimodal_fused` (metrics + traces + logs, zero hardcoded service names!)
- Exposure status: **EXPOSED** (previously evaluated in Hardening on metrics).
- Zero causal certifications issued; exact hypergeometric tie-aware scoring.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from scripts.titan_hardening_nezha_eval import (
    _load_day_metrics,
    _norm_svc,
    _parse_time_col,
    _robust_shift_features,
    _tie_aware_score,
)

RAW_BASE = "https://raw.githubusercontent.com/IntelligentDDS/Nezha/main/rca_data/"
_LOG_ERR_RE = re.compile(r"\b(?:error|exception|fail(?:ed|ure)?|timeout|timed out|refused|nullpointer|traceback|panic|5\d\d|fatal|severe|warn(?:ing)?)\b", re.I)
_TMPL_NORM_RE = re.compile(r"[0-9a-f]{16,}|\b\d+(?:\.\d+)?\b", re.I)
_LOCAL = threading.local()
_CLIS: list[httpx.Client] = []
_CLI_LOCK = threading.Lock()


def _cli() -> httpx.Client:
    c = getattr(_LOCAL, "c", None)
    if c is None:
        c = httpx.Client(timeout=45.0, follow_redirects=True, headers={"User-Agent": "OpsBlaze-Research/1.0"})
        _LOCAL.c = c
        with _CLI_LOCK:
            _CLIS.append(c)
    return c


def _list_day_files(day: str, kind: str) -> list[str]:
    r = _cli().get(f"https://api.github.com/repos/IntelligentDDS/Nezha/contents/rca_data/{day}/{kind}")
    if r.status_code != 200:
        return []
    return sorted(x["name"] for x in r.json() if x["name"].endswith(".csv"))


def _hhmm(dt: datetime) -> str:
    return dt.strftime("%H_%M")


def _stream_trace_minute(day: str, fname: str) -> dict[str, Any]:
    url = f"{RAW_BASE}{day}/trace/{fname}"
    svc_cnt: Counter[str] = Counter()
    svc_dur_sum: defaultdict[str, float] = defaultdict(float)
    svc_dur_sq: defaultdict[str, float] = defaultdict(float)
    op_cnt: Counter[tuple[str, str]] = Counter()
    svc_self_edges: Counter[tuple[str, str]] = Counter()
    span_svc: dict[str, str] = {}
    span_par: list[tuple[str, str]] = []
    bytes_read = 0
    try:
        with _cli().stream("GET", url) as r:
            if r.status_code != 200:
                return {"bytes": 0, "svc_cnt": {}, "svc_mean": {}, "op_cnt": {}, "edges": []}
            reader = csv.DictReader(r.iter_lines())
            for row in reader:
                bytes_read += 180
                svc = _norm_svc(row.get("PodName") or "")
                if not svc:
                    continue
                svc_cnt[svc] += 1
                op = (row.get("OperationName") or "").strip()[:80]
                if op:
                    op_cnt[f"{svc}|{op}"] += 1
                try:
                    d = float(row.get("Duration") or 0.0)
                    if math.isfinite(d) and d >= 0.0:
                        svc_dur_sum[svc] += d
                        svc_dur_sq[svc] += d * d
                except ValueError:
                    pass
                sid = row.get("SpanID") or ""
                pid = row.get("ParentID") or ""
                if sid and len(span_svc) < 40_000:
                    span_svc[sid] = svc
                    if pid and pid != "root":
                        span_par.append((svc, pid))
    except Exception:
        pass
    for svc, pid in span_par:
        p = span_svc.get(pid)
        if p and p != svc:
            svc_self_edges[(p, svc)] += 1
    svc_mean = {s: svc_dur_sum[s] / max(1, c) for s, c in svc_cnt.items()}
    return {
        "bytes": bytes_read,
        "svc_cnt": dict(svc_cnt),
        "svc_mean": svc_mean,
        "op_cnt": dict(op_cnt),
        "edges": [[u, v, c] for (u, v), c in svc_self_edges.most_common(60)],
    }


def _stream_log_minute(day: str, fname: str) -> dict[str, Any]:
    url = f"{RAW_BASE}{day}/log/{fname}"
    svc_total: Counter[str] = Counter()
    svc_err: Counter[str] = Counter()
    svc_exc_only: Counter[str] = Counter()
    svc_tmpls: defaultdict[str, Counter[str]] = defaultdict(Counter)
    bytes_read = 0
    try:
        with _cli().stream("GET", url) as r:
            if r.status_code != 200:
                return {"bytes": 0, "total": {}, "err": {}, "exc": {}, "tmpls": {}}
            reader = csv.DictReader(r.iter_lines())
            for row in reader:
                msg = row.get("Log") or ""
                bytes_read += len(msg) + 100
                svc = _norm_svc(row.get("PodName") or "")
                if not svc:
                    continue
                svc_total[svc] += 1
                if _LOG_ERR_RE.search(msg):
                    svc_err[svc] += 1
                low = msg.lower()
                if "exception" in low or "error" in low or "traceback" in low or "nullpointer" in low:
                    svc_exc_only[svc] += 1
                # Compact template signature (bounded per service to cap RAM)
                if len(svc_tmpls[svc]) < 120:
                    tkey = _TMPL_NORM_RE.sub("#", msg[:180]).strip()
                    svc_tmpls[svc][tkey] += 1
    except Exception:
        pass
    return {
        "bytes": bytes_read,
        "total": dict(svc_total),
        "err": dict(svc_err),
        "exc": dict(svc_exc_only),
        "tmpls": {s: dict(c) for s, c in svc_tmpls.items()},
    }


def _score_trace_diff(base_list: list[dict[str, Any]], inc_list: list[dict[str, Any]]) -> tuple[dict[str, float], dict[str, float]]:
    b_cnt: Counter[str] = Counter(); b_sum: defaultdict[str, float] = defaultdict(float); b_op: Counter[str] = Counter()
    i_cnt: Counter[str] = Counter(); i_sum: defaultdict[str, float] = defaultdict(float); i_op: Counter[str] = Counter()
    edges: Counter[tuple[str, str]] = Counter()
    for b in base_list:
        for s, c in b["svc_cnt"].items():
            b_cnt[s] += c
            b_sum[s] += b["svc_mean"].get(s, 0.0) * c
        for k, c in b["op_cnt"].items():
            b_op[k] += c
    for x in inc_list:
        for s, c in x["svc_cnt"].items():
            i_cnt[s] += c
            i_sum[s] += x["svc_mean"].get(s, 0.0) * c
        for k, c in x["op_cnt"].items():
            i_op[k] += c
        for u, v, c in x["edges"]:
            edges[(u, v)] += c

    all_s = set(b_cnt) | set(i_cnt)
    n_b = max(1, len(base_list))
    n_i = max(1, len(inc_list))
    raw: dict[str, float] = {}
    for s in all_s:
        bm = (b_sum[s] / b_cnt[s]) if b_cnt[s] else 0.0
        im = (i_sum[s] / i_cnt[s]) if i_cnt[s] else 0.0
        # Relative latency jump (log ratio resists single 100x outliers)
        lat_jump = math.log1p(max(0.0, (im - bm) / max(bm, 100.0))) if b_cnt[s] >= 2 and i_cnt[s] >= 2 else 0.0
        # Operation volume drop/missingness (catches return/exception short-circuits!)
        b_rate = b_cnt[s] / n_b
        i_rate = i_cnt[s] / n_i
        # Per-operation relative change summed across operations belonging to s
        op_shift = 0.0
        op_n = 0
        pref = f"{s}|"
        ops_s = {k for k in (set(b_op) | set(i_op)) if k.startswith(pref)}
        for k in ops_s:
            br = b_op[k] / n_b
            ir = i_op[k] / n_i
            if br >= 1.0 or ir >= 1.0:
                op_shift += abs(ir - br) / (br + 2.0)
                op_n += 1
        op_score = op_shift / max(1, op_n)
        vol_drop = max(0.0, (b_rate - i_rate) / (b_rate + 5.0))
        raw[s] = lat_jump * 1.4 + op_score * 0.8 + vol_drop * 0.5

    # Call-graph callee-aware propagation discount for latency jumps (helps network_delay/slow callee).
    callees: defaultdict[str, set[str]] = defaultdict(set)
    for (u, v), c in edges.items():
        if c >= 2 and u != v:
            callees[u].add(v)
    adj: dict[str, float] = {}
    for s, val in raw.items():
        ch_best = max((raw.get(ch, 0.0) for ch in callees.get(s, ())), default=0.0)
        adj[s] = val / (1.0 + 0.30 * ch_best) if ch_best > 0.4 else val
    return raw, adj


def _score_log_diff(base_list: list[dict[str, Any]], inc_list: list[dict[str, Any]]) -> dict[str, float]:
    n_b = max(1, len(base_list))
    n_i = max(1, len(inc_list))
    b_tot: Counter[str] = Counter(); b_err: Counter[str] = Counter(); b_exc: Counter[str] = Counter(); b_tmpl: defaultdict[str, Counter[str]] = defaultdict(Counter)
    i_tot: Counter[str] = Counter(); i_err: Counter[str] = Counter(); i_exc: Counter[str] = Counter(); i_tmpl: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for b in base_list:
        for s, c in b["total"].items(): b_tot[s] += c
        for s, c in b["err"].items(): b_err[s] += c
        for s, c in b["exc"].items(): b_exc[s] += c
        for s, td in b["tmpls"].items():
            b_tmpl[s].update(td)
    for x in inc_list:
        for s, c in x["total"].items(): i_tot[s] += c
        for s, c in x["err"].items(): i_err[s] += c
        for s, c in x["exc"].items(): i_exc[s] += c
        for s, td in x["tmpls"].items():
            i_tmpl[s].update(td)

    scores: dict[str, float] = {}
    for s in set(b_tot) | set(i_tot):
        br_e = b_err[s] / n_b; ir_e = i_err[s] / n_i
        br_x = b_exc[s] / n_b; ir_x = i_exc[s] / n_i
        err_jump = max(0.0, (ir_e - br_e) / math.sqrt(br_e + 1.0))
        exc_jump = max(0.0, (ir_x - br_x) / math.sqrt(br_x + 1.0))
        # Novel/surging log templates (directly catches `return` / `exception` code-path shifts!)
        novel = 0.0
        for tkey, ic in i_tmpl[s].items():
            bc = b_tmpl[s].get(tkey, 0) / n_b
            ir = ic / n_i
            if ir > bc * 2.0 + 0.5:
                novel += (ir - bc) / (bc + 1.0)
        # Disappeared templates (catches early `return` dropping downstream success logs!)
        dropped = 0.0
        for tkey, bc_tot in b_tmpl[s].items():
            br = bc_tot / n_b
            ir = i_tmpl[s].get(tkey, 0) / n_i
            if br >= 2.0 and ir < br * 0.4:
                dropped += (br - ir) / (br + 1.0)
        scores[s] = math.log1p(err_jump) * 1.1 + math.log1p(exc_jump) * 1.5 + math.log1p(novel) * 0.7 + math.log1p(dropped) * 0.9
    return scores


def _norm_dict(d: dict[str, float]) -> dict[str, float]:
    mx = max(d.values(), default=0.0)
    if mx <= 1e-9:
        return {k: 0.0 for k in d}
    return {k: v / mx for k, v in d.items()}


def main() -> None:
    t_start = time.perf_counter()
    root = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "nezha_rca"
    cache_path = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "nezha_multimodal_summaries.json"
    days = sorted(p.name for p in root.iterdir() if p.is_dir())

    # Plan minimal set of needed minute files strictly around fault windows [t0-3m .. t0+2m].
    day_faults: dict[str, list[dict[str, Any]]] = {}
    need_trace: set[tuple[str, str]] = set()
    need_log: set[tuple[str, str]] = set()
    for day in days:
        fl = json.loads((root / f"{day}-fault_list.json").read_text(encoding="utf-8"))
        avail_t = _list_day_files(day, "trace")
        avail_l = _list_day_files(day, "log")
        entries = []
        for _hr, lst in sorted(fl.items()):
            for ent in lst:
                t0 = _parse_time_col(ent["inject_time"])
                if t0 is None:
                    continue
                dt = datetime.fromtimestamp(t0, tz=UTC)
                b_tags = {_hhmm(dt - timedelta(minutes=m)) for m in (3, 2)}
                i_tags = {_hhmm(dt + timedelta(minutes=m)) for m in (0, 1, 2)}
                bt = [f for f in avail_t if f[:5] in b_tags] or avail_t[:1]
                it = [f for f in avail_t if f[:5] in i_tags]
                bl = [f for f in avail_l if f[:5] in b_tags] or avail_l[:1]
                il = [f for f in avail_l if f[:5] in i_tags]
                for f in (*bt, *it): need_trace.add((day, f))
                for f in (*bl, *il): need_log.add((day, f))
                entries.append({**ent, "t0": t0, "bt": bt, "it": it, "bl": bl, "il": il})
        day_faults[day] = entries

    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        tr_cache = {tuple(k.split("|")): v for k, v in cached["traces"].items()}
        lg_cache = {tuple(k.split("|")): v for k, v in cached["logs"].items()}
        print(f"LOADED CACHED NEZHA SUMMARIES: {len(tr_cache)} trace, {len(lg_cache)} log", flush=True)
    else:
        print(f"STREAMING {len(need_trace)} trace mins + {len(need_log)} log mins (0 B raw disk)...", flush=True)
        tr_cache: dict[tuple[str, str], dict[str, Any]] = {}
        lg_cache: dict[tuple[str, str], dict[str, Any]] = {}
        try:
            with ThreadPoolExecutor(max_workers=10) as pool:
                ft = {pool.submit(_stream_trace_minute, d, f): (d, f) for d, f in sorted(need_trace)}
                fl_f = {pool.submit(_stream_log_minute, d, f): (d, f) for d, f in sorted(need_log)}
                done = 0
                tot = len(ft) + len(fl_f)
                for fut in as_completed([*ft, *fl_f]):
                    if fut in ft:
                        tr_cache[ft[fut]] = fut.result()
                    else:
                        lg_cache[fl_f[fut]] = fut.result()
                    done += 1
                    if done % 80 == 0 or done == tot:
                        mb = (sum(v["bytes"] for v in tr_cache.values()) + sum(v["bytes"] for v in lg_cache.values())) / 1e6
                        print(f"PROGRESS {done}/{tot} (~{mb:.1f} MB streamed)", flush=True)
        finally:
            for c in _CLIS:
                c.close()
        cache_path.write_text(json.dumps({
            "traces": {f"{d}|{f}": v for (d, f), v in tr_cache.items()},
            "logs": {f"{d}|{f}": v for (d, f), v in lg_cache.items()},
        }), encoding="utf-8")

    # Score all 101 incidents cleanly separating information gain from fusion!
    all_cases = []
    by_sys: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for day in days:
        sys_name = "online_boutique" if day.startswith("2022-") else "trainticket"
        per_svc, _edges = _load_day_metrics(root / day)
        for ent in day_faults[day]:
            t0 = ent["t0"]
            gt_svc = _norm_svc(ent["inject_pod"])
            m_scores: dict[str, float] = {}
            for svc, (ts, mat, _cols) in per_svc.items():
                _, m3, n_inc = _robust_shift_features(ts, mat, t0)
                if n_inc:
                    m_scores[svc] = m3
            _, t_scores = _score_trace_diff(
                [tr_cache[(day, f)] for f in ent["bt"] if (day, f) in tr_cache],
                [tr_cache[(day, f)] for f in ent["it"] if (day, f) in tr_cache],
            )
            l_scores = _score_log_diff(
                [lg_cache[(day, f)] for f in ent["bl"] if (day, f) in lg_cache],
                [lg_cache[(day, f)] for f in ent["il"] if (day, f) in lg_cache],
            )
            nm = _norm_dict(m_scores)
            nt = _norm_dict(t_scores)
            nl = _norm_dict(l_scores)
            all_svcs = set(nm) | set(nt) | set(nl)
            fused = {s: round(0.8 * nm.get(s, 0.0) + 1.0 * nt.get(s, 0.0) + 1.2 * nl.get(s, 0.0), 4) for s in all_svcs}
            rec = {
                "day": day,
                "system": sys_name,
                "fault_type": ent["inject_type"],
                "gt_svc": gt_svc,
                "metrics_only": sorted(((s, round(v, 4)) for s, v in m_scores.items()), key=lambda x: (-x[1], x[0]))[:10],
                "traces_only": sorted(((s, round(v, 4)) for s, v in t_scores.items()), key=lambda x: (-x[1], x[0]))[:10],
                "logs_only": sorted(((s, round(v, 4)) for s, v in l_scores.items()), key=lambda x: (-x[1], x[0]))[:10],
                "multimodal_fused": sorted(fused.items(), key=lambda x: (-x[1], x[0]))[:10],
            }
            all_cases.append(rec)
            by_sys[sys_name].append(rec)

    methods = ("metrics_only", "traces_only", "logs_only", "multimodal_fused")
    out = {
        "dataset": "IntelligentDDS/Nezha rca_data (EXPOSED ON METRICS - MULTIMODAL DIAGNOSTIC)",
        "exposure_status": "EXPOSED_METRICS_PRIOR_FRESH_TRACES_LOGS",
        "trace_minutes_streamed": len(tr_cache),
        "log_minutes_streamed": len(lg_cache),
        "raw_trace_log_disk_bytes": 0,
        "approx_streamed_mb": round((sum(v["bytes"] for v in tr_cache.values()) + sum(v["bytes"] for v in lg_cache.values())) / 1e6, 2),
        "causal_certifications_issued": 0,
        "total_incidents": len(all_cases),
        "runtime_s": round(time.perf_counter() - t_start, 2),
        "overall": {m: _tie_aware_score(all_cases, m) for m in methods},
        "by_system": {k: {m: _tie_aware_score(cs, m) for m in methods} for k, cs in sorted(by_sys.items())},
    }
    dest = Path("docs/engineering/titan_enterprise_intelligence_omega/nezha_multimodal_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest} (~{out['approx_streamed_mb']} MB streamed, 0 B raw disk, {out['runtime_s']}s)")
    for grp, d in (("overall", out["overall"]), *out["by_system"].items()):
        print(f"\n=== {grp} ===")
        for m, s in d.items():
            print(f"  {m:20s} top1={s['top1']:.2f}/{s['n']} ({s['top1_rate']*100:.1f}%) top3={s['top3']:.2f}/{s['n']} ({s['top3_rate']*100:.1f}%) top5={s['top5']:.2f}/{s['n']} MRR={s['mrr']:.4f}")
            print(f"    by_type: {s['by_fault_type_top1']}")


if __name__ == "__main__":
    csv.field_size_limit(min(sys.maxsize, 10_000_000))
    main()
