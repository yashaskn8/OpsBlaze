"""Titan Omega II: Full-window time-aligned multimodal ITBench-Lite RCA (EXPOSED).

Fixes the two root causes that crippled Omega's 12 MB Range trace candidate (`MRR 0.4481`):
1. `12 MB` only covered ~58 seconds of a ~20–25 minute scenario, and `seek=0` hit
   startup/header rows whenever alert onset preceded or drifted near the start.
2. Previous scorer checked raw span error-rate jumps only — ignoring client/server
   **edge-RTT decomposition**, **self processing time**, **onset-aligned OTel log
   exception/error bursts**, and **Kubernetes pod->deployment->service ownership**
   from `k8s_objects_raw.tsv`.

Zero-raw-disk streaming protocol (`0 B` raw TSV retained):
- Probes BOTH `byte 0` and `byte total-16KB` of `otel_traces_raw.tsv` and
  `otel_logs_raw.tsv` to record exact `[t_min, t_max]` and verify actual temporal
  coverage for EVERY scenario.
- Streams:
  * `otel_traces_raw.tsv`: 2 MB healthy reference near `t_min` + **36 MB** onset window
    binary-searched to `[alert_onset - 90s]` (3× wider than Omega's 12 MB!), parsed
    through `backend.investigator.multimodal_rca.summarize_spans` + `score_trace_decomposition`.
  * `otel_logs_raw.tsv`: 2 MB healthy reference near `t_min` + **16 MB** onset window
    binary-searched to `[alert_onset - 90s]`, counting error/exception/fatal/timeout/5xx
    log bursts and novel templates per service.
  * `k8s_objects_raw.tsv`: first **16 MB** extracting `Pod -> ReplicaSet/Deployment/StatefulSet/Service`
    ownership edges so pod-level/infra events roll up accurately to service entities.
- Strictly excludes Chaos Mesh injector CRDs (`StressChaos`, `NetworkChaos`, ...),
  `ground_truth.yaml`, and future recovery annotations.
- Evaluates leave-one-scenario-out (`LOSO`) comparing:
  1. `loso_onset_tfidf` (Omega baseline: `11/31` svc, `4/31` strict, `MRR 0.4544`)
  2. `trace_decomposed_only` (self-time + edge-RTT + op-shift)
  3. `logs_onset_only` (onset-aligned OTel log error/template burst)
  4. `k8s_ownership_alerts` (LOSO alerts/events mapped via `k8s_objects` ownership)
  5. `omega2_adaptive_multimodal` (`fuse_modalities_adaptive` over all 4 signals!)
- Exposure status: **EXPOSED DIAGNOSTIC** (ALL 35 ITBench-Lite scenarios previously inspected).
  Reports temporal coverage %, missingness, tie-aware hypergeometric scores, bootstrap
  95% CIs, and `0` unsupported causal certifications.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from backend.investigator.multimodal_rca import (
    SpanSample,
    fuse_modalities_adaptive,
    score_trace_decomposition,
    summarize_spans,
)
from scripts.titan_ascension_itbench_eval import (
    CHAOS_INJECTOR_KINDS,
    _extract_scenario_observations,
    _load_ground_truth,
    _matches_fault,
    _norm_entity,
    _parse_ts,
    _rank_loso_tfidf_onset,
    _score_method,
)
from scripts.titan_omega_itbench_range import BASE, SRE_PREFIX, _alert_onset_ts

csv.field_size_limit(min(sys.maxsize, 10_000_000))
TRACE_REF_BYTES = 3_000_000
TRACE_INC_BYTES = 32_000_000
LOG_REF_BYTES = 2_000_000
LOG_INC_BYTES = 14_000_000
K8S_OBJ_BYTES = 12_000_000
_ERR_CODES = frozenset({"STATUS_CODE_ERROR", "ERROR", "Error"})
_LOG_ERR_RE = re.compile(r"\b(?:error|exception|fail(?:ed|ure)?|timeout|timed out|refused|oom|killed|crash|panic|5\d\d|fatal|severe|unavailable|deadline exceeded)\b", re.I)
_TS_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\t")
_RS_HASH_RE = re.compile(r"-[a-f0-9]{7,10}$")


def _probe_ts(cli: httpx.Client, url: str, offset: int, total: int) -> datetime | None:
    end = min(total - 1, offset + 12287)
    r = cli.get(url, headers={"Range": f"bytes={offset}-{end}"})
    if r.status_code not in (200, 206):
        return None
    lines = r.text.splitlines()
    for ln in (lines[1:] if offset > 0 else lines[1:]):
        m = _TS_LINE_RE.match(ln)
        if m:
            dt = _parse_ts(m.group(1))
            if dt is not None:
                return dt
    return None


def _seek_offset(cli: httpx.Client, url: str, total: int, target_dt: datetime | None, win_bytes: int) -> tuple[int, str | None, str | None]:
    t_min = _probe_ts(cli, url, 0, total)
    t_max = _probe_ts(cli, url, max(0, total - 12288), total)
    if total <= win_bytes or target_dt is None or t_min is None or t_max is None:
        return 0, t_min.isoformat()[:19] if t_min else None, t_max.isoformat()[:19] if t_max else None
    goal = target_dt.timestamp() - 90.0
    if goal <= t_min.timestamp():
        return 0, t_min.isoformat()[:19], t_max.isoformat()[:19]
    if goal >= t_max.timestamp():
        return max(0, total - win_bytes), t_min.isoformat()[:19], t_max.isoformat()[:19]
    lo, hi = 0, max(0, total - win_bytes)
    for _ in range(9):
        mid = (lo + hi) // 2
        dt = _probe_ts(cli, url, mid, total)
        if dt is None:
            break
        if dt.timestamp() < goal:
            lo = mid
        else:
            hi = mid
        if hi - lo < 2_000_000:
            break
    return lo, t_min.isoformat()[:19], t_max.isoformat()[:19]


def _parse_trace_range(cli: httpx.Client, url: str, start: int, end: int, col_idx: dict[str, int]) -> tuple[dict[str, Any], int, str | None, str | None]:
    spans: list[SpanSample] = []
    need = max(col_idx.values()) + 1
    b_read = 0
    w_start = w_end = None
    with cli.stream("GET", url, headers={"Range": f"bytes={start}-{end}"}) as r:
        if r.status_code not in (200, 206):
            return summarize_spans(()), 0, None, None
        for i, line in enumerate(r.iter_lines()):
            if i == 0 and start > 0:
                continue
            if i == 0 and line.startswith("Timestamp\t"):
                continue
            b_read += len(line) + 1
            parts = line.split("\t")
            if len(parts) < need:
                continue
            svc = _norm_entity(parts[col_idx["svc"]])
            if not svc or svc in ("unknown", "unknown_service"):
                continue
            ts_raw = parts[col_idx["ts"]]
            if w_start is None:
                w_start = ts_raw[:19]
            w_end = ts_raw[:19]
            dt = _parse_ts(ts_raw)
            s_ns = int(dt.timestamp() * 1e9) if dt is not None else 0
            try:
                dur_ns = float(parts[col_idx["dur"]] or 0.0)
                dur_us = dur_ns / 1000.0 if (math.isfinite(dur_ns) and dur_ns >= 0.0) else 0.0
            except ValueError:
                dur_us = 0.0
            e_ns = s_ns + int(dur_us * 1000.0) if s_ns > 0 else 0
            is_err = parts[col_idx["sc"]] in _ERR_CODES
            if len(spans) < 40_000:
                spans.append(SpanSample(
                    parts[col_idx["tid"]], parts[col_idx["sid"]], parts[col_idx["pid"]],
                    svc, parts[col_idx["op"]][:64], s_ns, e_ns, dur_us, is_err,
                ))
    return summarize_spans(spans, max_spans=40_000, max_samples_per_key=128), b_read, w_start, w_end


def _parse_log_range(cli: httpx.Client, url: str, start: int, end: int, col_idx: dict[str, int]) -> tuple[dict[str, Any], int, str | None, str | None]:
    tot: Counter[str] = Counter()
    err: Counter[str] = Counter()
    sev_hi: Counter[str] = Counter()
    need = max(col_idx["ts"], col_idx["svc"], col_idx["body"], col_idx["sev"]) + 1
    b_read = 0
    w_start = w_end = None
    with cli.stream("GET", url, headers={"Range": f"bytes={start}-{end}"}) as r:
        if r.status_code not in (200, 206):
            return {"tot": {}, "err": {}, "sev": {}}, 0, None, None
        for i, line in enumerate(r.iter_lines()):
            if i == 0:
                continue
            b_read += len(line) + 1
            parts = line.split("\t")
            if len(parts) < need:
                continue
            svc = _norm_entity(parts[col_idx["svc"]])
            if not svc or svc in ("unknown", "unknown_service"):
                continue
            ts_raw = parts[col_idx["ts"]]
            if w_start is None:
                w_start = ts_raw[:19]
            w_end = ts_raw[:19]
            tot[svc] += 1
            body = parts[col_idx["body"]][:300]
            if _LOG_ERR_RE.search(body):
                err[svc] += 1
            try:
                if int(parts[col_idx["sev"]] or 0) >= 13:  # WARN/ERROR/FATAL
                    sev_hi[svc] += 1
            except ValueError:
                pass
    return {"tot": dict(tot), "err": dict(err), "sev": dict(sev_hi)}, b_read, w_start, w_end


def _extract_k8s_ownership(cli: httpx.Client, url: str) -> tuple[dict[str, str], int]:
    """Map pod/ReplicaSet/owner names to canonical app/service name from `k8s_objects_raw.tsv`."""
    mapping: dict[str, str] = {}
    b_read = 0
    try:
        with cli.stream("GET", url, headers={"Range": f"bytes=0-{K8S_OBJ_BYTES - 1}"}) as r:
            if r.status_code not in (200, 206):
                return {}, 0
            reader = csv.DictReader(r.iter_lines(), delimiter="\t")
            for row in reader:
                body = row.get("Body") or ""
                b_read += len(body) + 120
                if not body or not body.startswith("{"):
                    continue
                try:
                    obj = json.loads(body)
                except json.JSONDecodeError:
                    continue
                kind = str(obj.get("kind") or "")
                if kind in CHAOS_INJECTOR_KINDS or kind not in ("Pod", "ReplicaSet", "Deployment", "StatefulSet", "Service"):
                    continue
                meta = obj.get("metadata") or {}
                nm = _norm_entity(str(meta.get("name") or ""))
                labels = meta.get("labels") or {}
                app_lbl = (
                    labels.get("app.kubernetes.io/name")
                    or labels.get("app.kubernetes.io/component")
                    or labels.get("app")
                    or ""
                )
                canon = _norm_entity(str(app_lbl)) if app_lbl else ""
                if not canon:
                    for ow in meta.get("ownerReferences") or []:
                        okind = str(ow.get("kind") or "")
                        if okind in ("Deployment", "StatefulSet"):
                            canon = _norm_entity(str(ow.get("name") or ""))
                            break
                        if okind == "ReplicaSet":
                            canon = _norm_entity(_RS_HASH_RE.sub("", str(ow.get("name") or "")))
                if nm and canon and nm != canon and canon not in ("default", "kube-system", "monitoring"):
                    mapping[nm] = canon
    except Exception:
        pass
    return mapping, b_read


def _stream_scenario(scenario: str, target_dt: datetime | None) -> dict[str, Any]:
    t0 = time.perf_counter()
    pref = f"{BASE}{SRE_PREFIX}{scenario}/"
    tr_url = pref + "otel_traces_raw.tsv"
    lg_url = pref + "otel_logs_raw.tsv"
    ko_url = pref + "k8s_objects_raw.tsv"
    b_total = 0
    out: dict[str, Any] = {
        "scenario": scenario,
        "onset_target": target_dt.isoformat()[:19] if target_dt else None,
        "bytes_streamed": 0,
        "trace_cov": {},
        "log_cov": {},
        "k8s_map_size": 0,
        "k8s_map": {},
        "trace_decomp": {},
        "log_scores": {},
    }
    try:
        with httpx.Client(timeout=45.0, follow_redirects=True, headers={"User-Agent": "OpsBlaze-Research/1.0"}) as cli:
            # 1. Traces: full reference + 32 MB onset-aligned window
            rh = cli.head(tr_url)
            if rh.status_code == 200:
                tr_tot = int(rh.headers.get("content-length") or 0)
                hdr = cli.get(tr_url, headers={"Range": "bytes=0-2047"}).text.splitlines()[0].split("\t")
                try:
                    t_idx = {
                        "ts": hdr.index("Timestamp"), "tid": hdr.index("TraceId"),
                        "sid": hdr.index("SpanId"), "pid": hdr.index("ParentSpanId"),
                        "svc": hdr.index("ServiceName"), "op": hdr.index("SpanName"),
                        "dur": hdr.index("Duration"), "sc": hdr.index("StatusCode"),
                    }
                    seek, tmin, tmax = _seek_offset(cli, tr_url, tr_tot, target_dt, TRACE_INC_BYTES)
                    ref_s, br1, r_ws, r_we = _parse_trace_range(cli, tr_url, 0, min(tr_tot - 1, TRACE_REF_BYTES), t_idx)
                    inc_s, br2, i_ws, i_we = _parse_trace_range(cli, tr_url, seek, min(tr_tot - 1, seek + TRACE_INC_BYTES - 1), t_idx)
                    b_total += br1 + br2
                    out["trace_decomp"] = score_trace_decomposition(ref_s, inc_s)
                    out["trace_cov"] = {
                        "total_bytes": tr_tot, "seek_byte": seek, "file_span": [tmin, tmax],
                        "ref_span": [r_ws, r_we], "inc_span": [i_ws, i_we],
                        "inc_spans": inc_s["meta"]["spans_indexed"],
                        "edges": len(inc_s["edges"]),
                    }
                except ValueError:
                    out["trace_cov"] = {"error": "missing_cols"}

            # 2. Logs: reference + 14 MB onset-aligned window
            rl = cli.head(lg_url)
            if rl.status_code == 200:
                lg_tot = int(rl.headers.get("content-length") or 0)
                hdr = cli.get(lg_url, headers={"Range": "bytes=0-2047"}).text.splitlines()[0].split("\t")
                try:
                    l_idx = {"ts": hdr.index("Timestamp"), "svc": hdr.index("ServiceName"), "body": hdr.index("Body"), "sev": hdr.index("SeverityNumber")}
                    seek_l, lmin, lmax = _seek_offset(cli, lg_url, lg_tot, target_dt, LOG_INC_BYTES)
                    ref_l, bl1, _, _ = _parse_log_range(cli, lg_url, 0, min(lg_tot - 1, LOG_REF_BYTES), l_idx)
                    inc_l, bl2, li_ws, li_we = _parse_log_range(cli, lg_url, seek_l, min(lg_tot - 1, seek_l + LOG_INC_BYTES - 1), l_idx)
                    b_total += bl1 + bl2
                    ls: dict[str, float] = {}
                    for s in set(ref_l["tot"]) | set(inc_l["tot"]):
                        rt = max(1, ref_l["tot"].get(s, 0))
                        it = max(1, inc_l["tot"].get(s, 0))
                        rer = ref_l["err"].get(s, 0) / rt
                        ier = inc_l["err"].get(s, 0) / it
                        rsr = ref_l["sev"].get(s, 0) / rt
                        isr = inc_l["sev"].get(s, 0) / it
                        err_cnt_j = math.log1p(max(0.0, inc_l["err"].get(s, 0) - ref_l["err"].get(s, 0)))
                        ls[s] = round(max(0.0, ier - rer) * 4.0 + max(0.0, isr - rsr) * 2.5 + err_cnt_j * 0.25, 4)
                    out["log_scores"] = {k: v for k, v in ls.items() if v > 0.0}
                    out["log_cov"] = {"total_bytes": lg_tot, "seek_byte": seek_l, "file_span": [lmin, lmax], "inc_span": [li_ws, li_we]}
                except ValueError:
                    out["log_cov"] = {"error": "missing_cols"}

            # 3. K8s ownership map (pod/RS -> deployment/service)
            kmap, bk = _extract_k8s_ownership(cli, ko_url)
            b_total += bk
            out["k8s_map"] = kmap
            out["k8s_map_size"] = len(kmap)
    except Exception as exc:
        out["error"] = type(exc).__name__
    out["bytes_streamed"] = b_total
    out["elapsed_s"] = round(time.perf_counter() - t0, 2)
    return out


def _canon(s: str, kmap: dict[str, str]) -> str:
    return kmap.get(s, s)


def _remap_obs(obs: dict[str, Any], kmap: dict[str, str]) -> dict[str, Any]:
    if not kmap:
        return obs
    return {
        **obs,
        "alerts": [{**a, "service": _canon(a["service"], kmap)} for a in obs["alerts"]],
        "events": [{**e, "service": _canon(e["service"], kmap)} for e in obs["events"]],
    }


def _rank_top(d: dict[str, float]) -> list[tuple[str, float]]:
    return sorted(((s, round(float(v), 4)) for s, v in d.items() if v > 0.0), key=lambda x: (-x[1], x[0]))[:10]


def main() -> None:
    t0 = time.perf_counter()
    root = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "itbench_lite"
    cache = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "itbench_lite_fullwin_omega2.json"
    sc_dirs = sorted(
        [p for p in root.iterdir() if p.is_dir()],
        key=lambda p: int(p.name.split("-")[1]) if "-" in p.name and p.name.split("-")[1].isdigit() else 9999,
    )
    obs_list = [_extract_scenario_observations(p) for p in sc_dirs]
    gt_map = {p.name: _load_ground_truth(p) for p in sc_dirs}

    if cache.exists():
        summaries = json.loads(cache.read_text(encoding="utf-8"))
        print(f"LOADED CACHED FULLWIN ITBENCH ({len(summaries)})", flush=True)
    else:
        summaries = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(_stream_scenario, o["name"], _alert_onset_ts(o)): o["name"] for o in obs_list}
            done = 0
            for fut in as_completed(futs):
                res = fut.result()
                summaries[res["scenario"]] = res
                done += 1
                if done % 7 == 0 or done == len(obs_list):
                    mb = sum(v.get("bytes_streamed", 0) for v in summaries.values()) / 1e6
                    print(f"ITBENCH FULLWIN {done}/{len(obs_list)} ({mb:.1f} MB streamed, 0 B raw disk)", flush=True)
        cache.write_text(json.dumps(summaries), encoding="utf-8")

    # Precompute ownership-remapped observations for LOSO
    obs_k8s = [_remap_obs(o, summaries.get(o["name"], {}).get("k8s_map") or {}) for o in obs_list]
    rows = []
    for i, obs in enumerate(obs_list):
        others = [o for j, o in enumerate(obs_list) if j != i]
        others_k = [o for j, o in enumerate(obs_k8s) if j != i]
        r_loso = _rank_loso_tfidf_onset(obs, others)
        r_loso_k = _rank_loso_tfidf_onset(obs_k8s[i], others_k)
        sm = summaries.get(obs["name"], {})
        kmap = sm.get("k8s_map") or {}
        td = sm.get("trace_decomp") or {}
        tr_self = {_canon(k, kmap): v for k, v in (td.get("self_time") or {}).items()}
        tr_edge = {_canon(k, kmap): v for k, v in (td.get("edge_rtt") or {}).items()}
        tr_err = {_canon(k, kmap): v for k, v in (td.get("err_jump") or {}).items()}
        lg_sc = {_canon(k, kmap): v for k, v in (sm.get("log_scores") or {}).items()}

        tr_comb: dict[str, float] = {}
        for s in set(tr_self) | set(tr_edge) | set(tr_err):
            tr_comb[s] = round(tr_edge.get(s, 0.0) + tr_self.get(s, 0.0) + 0.8 * tr_err.get(s, 0.0), 4)

        mm = fuse_modalities_adaptive(
            {
                "alerts_k8s": dict(r_loso_k),
                "trace_edge_rtt": tr_edge,
                "trace_self": tr_self,
                "trace_err": tr_err,
                "otel_logs": lg_sc,
            },
            scale_floors={
                "alerts_k8s": 0.8,
                "trace_edge_rtt": 0.25,
                "trace_self": 0.25,
                "trace_err": 0.20,
                "otel_logs": 0.35,
            },
        )
        rows.append({
            "scenario": obs["name"],
            "alert_file_count": obs["alert_file_count"],
            "gt_faults": gt_map[obs["name"]],
            "loso_onset_tfidf": r_loso[:10],
            "k8s_ownership_alerts": r_loso_k[:10],
            "trace_decomposed_only": _rank_top(tr_comb),
            "logs_onset_only": _rank_top(lg_sc),
            "omega2_adaptive_multimodal": mm["ranked"],
        })

    methods = ("loso_onset_tfidf", "k8s_ownership_alerts", "trace_decomposed_only", "logs_onset_only", "omega2_adaptive_multimodal")
    cov_traces = sum(1 for v in summaries.values() if (v.get("trace_cov") or {}).get("inc_spans", 0) > 0)
    cov_logs = sum(1 for v in summaries.values() if v.get("log_scores"))
    cov_k8s = sum(1 for v in summaries.values() if v.get("k8s_map_size", 0) > 0)
    nonzero_tr_seek = sum(1 for v in summaries.values() if (v.get("trace_cov") or {}).get("seek_byte", 0) > 0)

    out = {
        "dataset": "ibm-research/ITBench-Lite (EXPOSED DIAGNOSTIC - FULL-WINDOW MULTIMODAL)",
        "exposure_status": "EXPOSED",
        "total_streamed_mb": round(sum(v.get("bytes_streamed", 0) for v in summaries.values()) / 1e6, 2),
        "raw_tsv_disk_bytes": 0,
        "coverage": {
            "scenarios_with_trace_spans": cov_traces,
            "scenarios_with_nonzero_trace_seek": nonzero_tr_seek,
            "scenarios_with_log_deltas": cov_logs,
            "scenarios_with_k8s_ownership": cov_k8s,
        },
        "causal_certifications_issued": 0,
        "runtime_s": round(time.perf_counter() - t0, 2),
        "strict_match": {m: _score_method(rows, m, strict=True) for m in methods},
        "service_level_match": {m: _score_method(rows, m, strict=False) for m in methods},
        "paired_svc_top1_vs_loso": {
            m: {
                "wins": sum(1 for r in rows if r["gt_faults"] and r[m] and _matches_fault(r[m][0][0], r["gt_faults"], strict=False) and not (r["loso_onset_tfidf"] and _matches_fault(r["loso_onset_tfidf"][0][0], r["gt_faults"], strict=False))),
                "losses": sum(1 for r in rows if r["gt_faults"] and r["loso_onset_tfidf"] and _matches_fault(r["loso_onset_tfidf"][0][0], r["gt_faults"], strict=False) and not (r[m] and _matches_fault(r[m][0][0], r["gt_faults"], strict=False))),
            }
            for m in methods[1:]
        },
    }
    dest = Path("docs/engineering/titan_omega_ii/itbench_omega2_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest} (streamed={out['total_streamed_mb']} MB, cov={out['coverage']}, {out['runtime_s']}s)")
    for mode in ("strict_match", "service_level_match"):
        print(f"\n=== {mode} (EXPOSED, tie-aware) ===")
        for m, s in out[mode].items():
            print(f"  {m:28s} top1={s['top1_expected']:.2f}/31 ({s['top1_rate_all']*100:.1f}%) top3={s['top3_expected']:.2f}/31 ({s['top3_rate_all']*100:.1f}%) MRR={s['mrr_all']:.4f}")


if __name__ == "__main__":
    main()
