"""Time-aligned HTTP Range-seeked multimodal RCA on ITBench-Lite (EXPOSED diagnostic).

Fixes the pre-fault 10 MB prefix bias rejected in Operation Titan Enterprise Hardening:
- Uses ONLY the legitimate operational Prometheus alert `activeAt` timestamp (NO
  ground_truth.yaml, NO fault-injection metadata, NO future recovery windows!).
- Binary-searches `otel_traces_raw.tsv` via tiny 4 KiB HTTP `206` Range probes
  (~10 probes = ~40 KiB) to jump straight to `alert_onset - 60s`.
- Streams a bounded 12 MB window centered directly on the active incident
  (`[alert_onset - 60s, ...]`), keeping **0 bytes** of raw TSV on disk.
- Also extracts alert-window Kubernetes warning events & call-graph topology,
  evaluating:
  1. `loso_onset_tfidf` (alerts + k8s events only — previous best baseline)
  2. `range_aligned_trace_only` (duration/error jump inside onset window)
  3. `range_aligned_multimodal` (alerts + k8s events + onset-aligned trace errors/latency + call-graph leaf attenuation)

Exposure disclosure: ALL 35 ITBench-Lite scenarios are **EXPOSED diagnostics**
(previously inspected in Ascension & Hardening). Never claim as fresh holdout!
Exact hypergeometric tie-aware scoring; `0` unsupported causal certifications.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from scripts.titan_ascension_itbench_eval import (
    _extract_scenario_observations,
    _load_ground_truth,
    _norm_entity,
    _parse_ts,
    _rank_loso_tfidf_onset,
    _score_method,
)

SHA = "d0916b08ba421ce5e672e9ad68aa947d938dfef0"
SRE_PREFIX = "snapshots/sre/v0.2-B96DF826-4BB2-4B62-97AB-6D84254C53D7/"
BASE = f"https://huggingface.co/datasets/ibm-research/ITBench-Lite/resolve/{SHA}/"
WINDOW_STREAM_BYTES = 12_000_000  # 12 MB centered at legitimate alert onset, 0 B raw disk
MAX_SPANS = 160_000
_ERR_CODES = frozenset({"STATUS_CODE_ERROR", "ERROR", "Error"})
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\t")
_APP_ALERT_IGNORE = frozenset({"Watchdog", "PrometheusNotConnectedToAlertmanagers", "KubeControllerManagerDown", "KubeSchedulerDown", "KubeClientCertificateExpiration"})


def _alert_onset_ts(obs: dict[str, Any]) -> datetime | None:
    """Earliest operational application alert onset (strictly ignores infra Watchdog noise)."""
    app_ts = [a["ts"] for a in obs["alerts"] if a["ts"] is not None and a["alertname"] not in _APP_ALERT_IGNORE]
    if app_ts:
        return min(app_ts)
    all_ts = [a["ts"] for a in obs["alerts"] if a["ts"] is not None]
    if all_ts:
        return min(all_ts)
    ev_ts = [e["ts"] for e in obs["events"] if e["ts"] is not None]
    return min(ev_ts) if ev_ts else None


def _probe_ts_at(cli: httpx.Client, url: str, offset: int, total: int) -> datetime | None:
    end = min(total - 1, offset + 8191)
    r = cli.get(url, headers={"Range": f"bytes={offset}-{end}"})
    if r.status_code not in (200, 206):
        return None
    for ln in r.text.splitlines()[1 if offset > 0 else 1:]:
        m = _TS_RE.match(ln)
        if m:
            dt = _parse_ts(m.group(1))
            if dt is not None:
                return dt
    return None


def _seek_and_stream_window(scenario: str, target_dt: datetime | None) -> dict[str, Any]:
    url = f"{BASE}{SRE_PREFIX}{scenario}/otel_traces_raw.tsv"
    t0 = time.perf_counter()
    probes = 0
    seek_byte = 0
    bytes_read = 0
    rows_read = 0
    svc_spans: Counter[str] = Counter()
    svc_errs: Counter[str] = Counter()
    svc_slow: Counter[str] = Counter()
    span_map: dict[str, tuple[str, str]] = {}
    edges: Counter[tuple[str, str]] = Counter()
    pre_err: Counter[str] = Counter()
    pre_spans: Counter[str] = Counter()
    win_start_str = None
    win_end_str = None

    try:
        with httpx.Client(timeout=45.0, follow_redirects=True, headers={"User-Agent": "OpsBlaze-Research/1.0"}) as cli:
            rh = cli.head(url)
            if rh.status_code != 200:
                return {"scenario": scenario, "http_status": rh.status_code, "bytes_read": 0, "edges": [], "svc": {}}
            total = int(rh.headers.get("content-length") or 0)
            # Fetch header line separately (<2 KiB)
            r0 = cli.get(url, headers={"Range": "bytes=0-2047"})
            header_line = r0.text.splitlines()[0] if r0.text else ""
            header = header_line.split("\t")
            try:
                idx_ts = header.index("Timestamp")
                idx_sid = header.index("SpanId")
                idx_pid = header.index("ParentSpanId")
                idx_svc = header.index("ServiceName")
                idx_dur = header.index("Duration")
                idx_sc = header.index("StatusCode")
            except ValueError:
                return {"scenario": scenario, "error": "missing_cols", "bytes_read": 0, "edges": [], "svc": {}}
            need = max(idx_ts, idx_sid, idx_pid, idx_svc, idx_dur, idx_sc) + 1

            # Binary-search legitimate alert onset minus 60s (max 12 tiny 8 KiB Range probes).
            if total > WINDOW_STREAM_BYTES and target_dt is not None:
                goal_epoch = target_dt.timestamp() - 60.0
                lo, hi = 0, max(0, total - WINDOW_STREAM_BYTES)
                for _ in range(10):
                    mid = (lo + hi) // 2
                    dt = _probe_ts_at(cli, url, mid, total)
                    probes += 1
                    if dt is None:
                        break
                    if dt.timestamp() < goal_epoch:
                        lo = mid
                    else:
                        hi = mid
                    if hi - lo < 2_000_000:
                        break
                seek_byte = lo

            # Tiny healthy pre-onset baseline sample at byte ~200 KB (400 KB) for delta comparison
            pre_end = min(total - 1, 600_000)
            if seek_byte > 1_000_000 and pre_end > 4000:
                with cli.stream("GET", url, headers={"Range": f"bytes=2048-{pre_end}"}) as rp:
                    for i, ln in enumerate(rp.iter_lines()):
                        if i == 0:
                            continue
                        parts = ln.split("\t")
                        if len(parts) < need:
                            continue
                        svc = _norm_entity(parts[idx_svc])
                        if not svc:
                            continue
                        pre_spans[svc] += 1
                        if parts[idx_sc] in _ERR_CODES:
                            pre_err[svc] += 1

            # Stream alert-aligned onset window directly from seek_byte (0 B raw disk)
            end_byte = min(total - 1, seek_byte + WINDOW_STREAM_BYTES - 1)
            with cli.stream("GET", url, headers={"Range": f"bytes={seek_byte}-{end_byte}"}) as r:
                for i, line in enumerate(r.iter_lines()):
                    if i == 0 and seek_byte > 0:
                        continue  # skip truncated first partial line
                    bytes_read += len(line) + 1
                    parts = line.split("\t")
                    if len(parts) < need:
                        continue
                    svc = _norm_entity(parts[idx_svc])
                    if not svc or svc in ("unknown", "unknown_service"):
                        continue
                    ts = parts[idx_ts]
                    if win_start_str is None:
                        win_start_str = ts[:19]
                    win_end_str = ts[:19]
                    rows_read += 1
                    svc_spans[svc] += 1
                    if parts[idx_sc] in _ERR_CODES:
                        svc_errs[svc] += 1
                    try:
                        dur = float(parts[idx_dur] or 0.0)
                        if math.isfinite(dur) and dur > 500_000_000.0:
                            svc_slow[svc] += 1
                    except ValueError:
                        pass
                    sid, pid = parts[idx_sid], parts[idx_pid]
                    if sid and len(span_map) < MAX_SPANS:
                        span_map[sid] = (svc, pid)
    except Exception as exc:
        return {"scenario": scenario, "error": type(exc).__name__, "bytes_read": bytes_read, "edges": [], "svc": {}}

    for _sid, (svc, pid) in span_map.items():
        par = span_map.get(pid)
        if par is not None and par[0] != svc:
            edges[(par[0], svc)] += 1

    svc_summary = {}
    for s, cnt in svc_spans.items():
        p_sp = pre_spans[s]
        p_er = pre_err[s] / p_sp if p_sp >= 10 else 0.0
        cur_er = svc_errs[s] / max(1, cnt)
        svc_summary[s] = {
            "spans": cnt,
            "errors": svc_errs[s],
            "slow": svc_slow[s],
            "err_rate": round(cur_er, 5),
            "err_rate_delta": round(max(0.0, cur_er - p_er), 5),
            "slow_rate": round(svc_slow[s] / max(1, cnt), 5),
        }
    return {
        "scenario": scenario,
        "http_status": 200,
        "total_bytes": total,
        "seek_byte": seek_byte,
        "range_probes": probes,
        "bytes_read": bytes_read,
        "rows_read": rows_read,
        "win_start": win_start_str,
        "win_end": win_end_str,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "edges": [[u, v, c] for (u, v), c in edges.most_common(120)],
        "svc": svc_summary,
    }


def _rank_range_multimodal(
    obs: dict[str, Any],
    trace_win: dict[str, Any],
    others_obs: list[dict[str, Any]],
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    loso = dict(_rank_loso_tfidf_onset(obs, others_obs))
    svc = trace_win.get("svc") or {}
    edges = [(u, v) for u, v, c in (trace_win.get("edges") or []) if c >= 3 and u != v]
    callees: defaultdict[str, set[str]] = defaultdict(set)
    for u, v in edges:
        callees[u].add(v)

    # Trace-only error-rate JUMP (relative to pre-onset baseline) + slow ratio.
    # Excludes load-generator if it is purely an upstream caller with anomalous callees.
    tr_scores: dict[str, float] = {}
    for s, info in svc.items():
        spans = int(info["spans"])
        if spans < 3:
            continue
        conf = min(1.0, math.log1p(spans) / math.log1p(40.0))
        tr_scores[s] = round(conf * (info["err_rate_delta"] * 5.0 + info["slow_rate"] * 2.0), 4)

    # Apply downstream error propagation discount to trace-only scores.
    tr_adj: dict[str, float] = {}
    for s, v in tr_scores.items():
        ch_best = max((tr_scores.get(ch, 0.0) for ch in callees.get(s, ())), default=0.0)
        tr_adj[s] = round(v / (1.0 + 1.2 * ch_best), 4) if ch_best > 0.08 else v
    trace_only_ranked = sorted(tr_adj.items(), key=lambda x: (-x[1], x[0]))

    # Multimodal fusion: normalized LOSO alerts/events + onset-aligned trace jump.
    all_s = set(loso) | set(tr_adj)
    max_l = max(loso.values(), default=1.0) or 1.0
    max_t = max(tr_adj.values(), default=1.0) or 1.0
    fused: dict[str, float] = {}
    for s in all_s:
        lv = loso.get(s, 0.0) / max_l
        tv = tr_adj.get(s, 0.0) / max_t if max(tr_adj.values(), default=0.0) > 0.0 else 0.0
        fused[s] = round(lv + 0.55 * tv, 4)
    fused_ranked = sorted(fused.items(), key=lambda x: (-x[1], x[0]))
    return trace_only_ranked, fused_ranked


def main() -> None:
    t0 = time.perf_counter()
    root = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "itbench_lite"
    cache = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "itbench_lite_range_traces.json"
    sc_dirs = sorted(
        [p for p in root.iterdir() if p.is_dir()],
        key=lambda p: int(p.name.split("-")[1]) if "-" in p.name and p.name.split("-")[1].isdigit() else 9999,
    )
    obs_list = [_extract_scenario_observations(p) for p in sc_dirs]
    gt_map = {p.name: _load_ground_truth(p) for p in sc_dirs}

    if cache.exists():
        summaries = json.loads(cache.read_text(encoding="utf-8"))
        print(f"LOADED CACHED RANGE SUMMARIES ({len(summaries)})", flush=True)
    else:
        summaries = {}
        with ThreadPoolExecutor(max_workers=10) as pool:
            futs = {pool.submit(_seek_and_stream_window, o["name"], _alert_onset_ts(o)): o["name"] for o in obs_list}
            done = 0
            for fut in as_completed(futs):
                res = fut.result()
                summaries[res["scenario"]] = res
                done += 1
                if done % 7 == 0 or done == len(obs_list):
                    mb = sum(v.get("bytes_read", 0) for v in summaries.values()) / 1e6
                    print(f"SEEK+STREAM {done}/{len(obs_list)} ({mb:.1f} MB window data, 0 B raw disk)", flush=True)
        cache.write_text(json.dumps(summaries), encoding="utf-8")

    rows = []
    for i, obs in enumerate(obs_list):
        others = [o for j, o in enumerate(obs_list) if j != i]
        r_loso = _rank_loso_tfidf_onset(obs, others)
        r_tr, r_mm = _rank_range_multimodal(obs, summaries.get(obs["name"], {}), others)
        rows.append({
            "scenario": obs["name"],
            "alert_file_count": obs["alert_file_count"],
            "gt_faults": gt_map[obs["name"]],
            "loso_onset_tfidf": r_loso[:10],
            "range_aligned_trace_only": r_tr[:10],
            "range_aligned_multimodal": r_mm[:10],
        })

    methods = ("loso_onset_tfidf", "range_aligned_trace_only", "range_aligned_multimodal")
    out = {
        "dataset": "ibm-research/ITBench-Lite (EXPOSED DIAGNOSTIC - NOT FRESH HOLDOUT)",
        "exposure_status": "EXPOSED",
        "total_streamed_mb": round(sum(v.get("bytes_read", 0) for v in summaries.values()) / 1e6, 2),
        "raw_tsv_disk_bytes": 0,
        "non_zero_seeks": sum(1 for v in summaries.values() if v.get("seek_byte", 0) > 0),
        "avg_edges": round(sum(len(v.get("edges", [])) for v in summaries.values()) / max(1, len(summaries)), 2),
        "causal_certifications_issued": 0,
        "runtime_s": round(time.perf_counter() - t0, 2),
        "strict_match": {m: _score_method(rows, m, strict=True) for m in methods},
        "service_level_match": {m: _score_method(rows, m, strict=False) for m in methods},
    }
    dest = Path("docs/engineering/titan_enterprise_intelligence_omega/itbench_range_multimodal_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest} (streamed={out['total_streamed_mb']} MB, seeks={out['non_zero_seeks']}/35, avg_edges={out['avg_edges']}, {out['runtime_s']}s)")
    for mode in ("strict_match", "service_level_match"):
        print(f"\n=== {mode} (EXPOSED, tie-aware) ===")
        for m, s in out[mode].items():
            print(f"  {m:28s} top1={s['top1_expected']:.2f}/31 ({s['top1_rate_all']*100:.1f}%) top3={s['top3_expected']:.2f}/31 ({s['top3_rate_all']*100:.1f}%) top5={s['top5_expected']:.2f}/31 MRR={s['mrr_all']:.4f}")


if __name__ == "__main__":
    main()
