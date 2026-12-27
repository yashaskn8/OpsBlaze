"""TITAN OMEGA XI Workstream 5: Real Operational Causal Accuracy Recovery on OpenRCA (Bank & Telecom).

Evaluates 43 historical enterprise incidents across:
- Bank: 2021_03_04, 2021_03_06 (27 cases)
- Telecom: 2020_04_11, 2020_05_22, 2020_05_23 (16 cases)

Generalized, zero-hardcoding improvements evaluated against the frozen OMEGA IX/X baseline:
1. Balanced pre/post bounded trace & log windows (prevents high-traffic pre-windows from starving
   post-fault trace/log capture).
2. Standard OpenTelemetry downstream peer/datastore span attribution (`dsName` -> downstream peer
   child span, computing caller self-time and leaf-error attribution without hardcoding any service name).
3. Distinct sensor-series separation (`itemid` when present) preventing unrelated host sensors from
   colliding in a single time series.
4. OMEGA XI Causal Engine v4 (`CausalEngineConfig.omega_xi_v4()`):
   - Linear/monotonic counter detrending (prevents cumulative OS/DB counters from triggering false steps).
   - Pre->post boundary continuity contrast (attenuates pre-existing drift, rewards onset-aligned steps).
   - Coarse-bin multimodal fusion (allows trace self-time & log novelty to participate alongside 60s metrics).

Zero benchmark service names or expected answers are encoded anywhere.
Downloads strictly ONE date at a time into a temporary directory and deletes raw CSVs immediately after.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.incident_windows import IncidentWindowIndex  # noqa: E402
from scripts.openrca_input_integrity import check_cached, checked_fetch, frozen_day  # noqa: E402

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case  # noqa: E402
from backend.evaluation.enriched_rca_features import (  # noqa: E402
    extract_enriched_log_features,
    extract_enriched_trace_features,
    extract_observed_trace_features,
)

HF_BASE = "https://huggingface.co/datasets/cdreetz/OpenRCA/resolve/main"
OMEGA_IX_BASELINE_PATH = ROOT / "docs/engineering/TITAN_OMEGA_IX_FRESH_EVALUATION_RESULTS.json"
OUT_EVAL = ROOT / "docs/engineering/TITAN_OMEGA_XI_CAUSAL_EVALUATION.json"
OUT_MISS = ROOT / "docs/engineering/TITAN_OMEGA_XI_CAUSAL_MISS_LEDGER.json"

DEFAULT_DATES: tuple[tuple[str, str], ...] = (
    ("Bank", "2021_03_04"),
    ("Bank", "2021_03_06"),
    ("Telecom", "2020_04_11"),
    ("Telecom", "2020_05_22"),
    ("Telecom", "2020_05_23"),
)

PRE_S = 900
POST_S = 600
BIN_S = 60
PRE_TRACE_CAP = 100_000
POST_TRACE_CAP = 100_000
PRE_LOG_CAP = 75_000
POST_LOG_CAP = 75_000


class _UnmeasuredSpan(tuple):
    """Historical feature only: client-inferred peer, or duration missing in source."""


def _git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "unknown"


def _download_file(url: str, dest: Path) -> str:
    from scripts.historical_evidence_io import download_source
    return download_source(url, dest, agent="OpsBlaze-OMEGA-XI/1.0", timeout=180)


def _load_records_for_date(system: str, date_str: str, tmp_dir: Path) -> tuple[list[dict[str, Any]], str]:
    rec_path = tmp_dir / f"{system}_record.csv"
    if not rec_path.exists():
        rec_sha = checked_fetch(_download_file, f"{HF_BASE}/{system}/record.csv", rec_path, stream_computes_sha=True)
    else:
        rec_sha = check_cached(f"{HF_BASE}/{system}/record.csv", rec_path)
    target_prefix = date_str.replace("_", "-")
    rows = []
    with rec_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for idx, row in enumerate(csv.DictReader(fh)):
            if str(row.get("datetime", "")).startswith(target_prefix):
                ts = float(row["timestamp"])
                if ts > 1e12:
                    ts /= 1000.0
                rows.append({
                    "case_id": f"openrca_{system.lower()}_{date_str}_{idx:03d}",
                    "system": system,
                    "date": date_str,
                    "inject_time": ts,
                    "root": str(row["component"]).strip(),
                    "fault": str(row["reason"]).strip(),
                    "level": str(row.get("level", "")).strip(),
                })
    return rows, rec_sha


def _extract_bank_date_cases(
    date_str: str,
    cases: list[dict[str, Any]],
    date_dir: Path,
    *,
    fetch: Callable[[str, Path], str] = _download_file,
    include_observed_traces: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    file_shas: dict[str, str] = {}
    m_path = date_dir / "metric_container.csv"
    l_path = date_dir / "log_service.csv"
    t_path = date_dir / "trace_span.csv"
    file_shas["metric_container.csv"] = checked_fetch(fetch, f"{HF_BASE}/Bank/telemetry/{date_str}/metric/metric_container.csv", m_path, stream_computes_sha=fetch is _download_file)
    file_shas["log_service.csv"] = checked_fetch(fetch, f"{HF_BASE}/Bank/telemetry/{date_str}/log/log_service.csv", l_path, stream_computes_sha=fetch is _download_file)
    file_shas["trace_span.csv"] = checked_fetch(fetch, f"{HF_BASE}/Bank/telemetry/{date_str}/trace/trace_span.csv", t_path, stream_computes_sha=fetch is _download_file)

    windows = IncidentWindowIndex([(c["inject_time"] - PRE_S, c["inject_time"], c["inject_time"] + POST_S) for c in cases])
    m_bins: list[dict[str, dict[int, list[float]]]] = [defaultdict(lambda: defaultdict(list)) for _ in cases]
    cands_per_case: list[set[str]] = [set() for _ in cases]

    with m_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                ts = float(row["timestamp"])
                val = float(row["value"])
            except (TypeError, ValueError, KeyError):
                continue
            if not math.isfinite(val):
                continue
            svc = str(row["cmdb_id"]).strip()
            kpi = str(row["kpi_name"]).strip()
            col = f"{svc}_{kpi}"
            for ci, (w0, _inj, w1) in windows.matches(ts):
                if w0 <= ts <= w1:
                    b = int((ts - w0) // BIN_S)
                    m_bins[ci][col][b].append(val)
                    cands_per_case[ci].add(svc)

    # Balanced pre/post log windows so pre-window volume never starves post-fault logs
    pre_logs: list[deque[tuple[float, str, str]]] = [deque(maxlen=PRE_LOG_CAP) for _ in cases]
    post_logs: list[list[tuple[float, str, str]]] = [[] for _ in cases]
    with l_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                ts = float(row["timestamp"])
            except (TypeError, ValueError, KeyError):
                continue
            svc = str(row["cmdb_id"]).strip()
            msg = str(row.get("value") or "")
            for ci, (w0, inj, w1) in windows.matches(ts):
                if w0 <= ts < inj:
                    pre_logs[ci].append((ts, svc, msg))
                    cands_per_case[ci].add(svc)
                elif inj <= ts <= w1 and len(post_logs[ci]) < POST_LOG_CAP:
                    post_logs[ci].append((ts, svc, msg))
                    cands_per_case[ci].add(svc)

    # Balanced pre/post trace windows so pre-window volume never starves post-fault spans
    pre_traces: list[deque[tuple[str, str, str | None, str, str, float, float, Any]]] = [
        deque(maxlen=PRE_TRACE_CAP) for _ in cases
    ]
    post_traces: list[list[tuple[str, str, str | None, str, str, float, float, Any]]] = [[] for _ in cases]
    with t_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                ts_ms = float(row["timestamp"])
                ts = ts_ms / 1000.0 if ts_ms > 1e12 else ts_ms
                dur_us = float(row.get("duration") or 0.0) * 1000.0
            except (TypeError, ValueError, KeyError):
                continue
            svc = str(row["cmdb_id"]).strip()
            tid = str(row.get("trace_id") or "")
            sid = str(row.get("span_id") or "")
            pid = str(row.get("parent_id") or "") or None
            item = (tid, sid, pid, svc, "", ts, dur_us, None)
            if include_observed_traces and not row.get("duration"):
                item = _UnmeasuredSpan(item)
            for ci, (w0, inj, w1) in windows.matches(ts):
                if w0 <= ts < inj:
                    pre_traces[ci].append(item)
                    cands_per_case[ci].add(svc)
                elif inj <= ts <= w1 and len(post_traces[ci]) < POST_TRACE_CAP:
                    post_traces[ci].append(item)
                    cands_per_case[ci].add(svc)

    pre_bins = PRE_S // BIN_S
    tot_bins = (PRE_S + POST_S) // BIN_S
    built = []
    for ci, c in enumerate(cases):
        series: dict[str, tuple[list[float], list[float]]] = {}
        for col, bmap in m_bins[ci].items():
            pre_vals = [sum(bmap[b]) / len(bmap[b]) for b in range(pre_bins) if b in bmap]
            post_vals = [sum(bmap[b]) / len(bmap[b]) for b in range(pre_bins, tot_bins) if b in bmap]
            if len(pre_vals) >= 5 and len(post_vals) >= 5:
                series[col] = (pre_vals, post_vals)
        cands = sorted(cands_per_case[ci])
        cand_set = set(cands)
        combined_logs = list(pre_logs[ci]) + post_logs[ci]
        combined_traces = list(pre_traces[ci]) + post_traces[ci]
        log_v2 = extract_enriched_log_features(combined_logs, inject_time=c["inject_time"], candidate_services=cand_set) if combined_logs else None
        trace_v2 = extract_enriched_trace_features(combined_traces, inject_time=c["inject_time"], candidate_services=cand_set) if combined_traces else None
        built.append({
            **c,
            "candidates": cands,
            "series": series,
            "log_v2": log_v2,
            **({"observed_trace": extract_observed_trace_features(
                (r for r in combined_traces if not isinstance(r, _UnmeasuredSpan)),
                inject_time=c["inject_time"], candidate_services=cand_set,
            )} if include_observed_traces else {}),
            "trace_v2": trace_v2,
            "telemetry_counts": {
                "metric_series": len(series),
                "pre_logs": len(pre_logs[ci]),
                "post_logs": len(post_logs[ci]),
                "pre_traces": len(pre_traces[ci]),
                "post_traces": len(post_traces[ci]),
            },
        })
    return built, file_shas


def _extract_telecom_date_cases(
    date_str: str,
    cases: list[dict[str, Any]],
    date_dir: Path,
    *,
    fetch: Callable[[str, Path], str] = _download_file,
    include_observed_traces: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    file_shas: dict[str, str] = {}
    metric_files = ("metric_container.csv", "metric_middleware.csv", "metric_node.csv", "metric_service.csv")
    m_paths = []
    for mf in metric_files:
        p = date_dir / mf
        try:
            file_shas[mf] = checked_fetch(fetch, f"{HF_BASE}/Telecom/telemetry/{date_str}/metric/{mf}", p, stream_computes_sha=fetch is _download_file)
            m_paths.append(p)
        except Exception:
            if frozen_day("Telecom", date_str):
                raise
    t_path = date_dir / "trace_span.csv"
    has_trace = False
    try:
        file_shas["trace_span.csv"] = checked_fetch(fetch, f"{HF_BASE}/Telecom/telemetry/{date_str}/trace/trace_span.csv", t_path, stream_computes_sha=fetch is _download_file)
        has_trace = True
    except Exception:
        if frozen_day("Telecom", date_str):
            raise

    windows = IncidentWindowIndex([(c["inject_time"] - PRE_S, c["inject_time"], c["inject_time"] + POST_S) for c in cases])
    m_bins: list[dict[str, dict[int, list[float]]]] = [defaultdict(lambda: defaultdict(list)) for _ in cases]
    cands_per_case: list[set[str]] = [set() for _ in cases]

    for mp in m_paths:
        with mp.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                try:
                    ts = float(row["timestamp"])
                    if ts > 1e12:
                        ts /= 1000.0
                    val = float(row["value"])
                except (TypeError, ValueError, KeyError):
                    continue
                if not math.isfinite(val):
                    continue
                svc = str(row["cmdb_id"]).strip()
                kpi_name = str(row.get("name") or row.get("kpi_name") or "kpi").strip()
                item_id = str(row.get("itemid") or "").strip()
                # Separate distinct sensor itemids so unrelated host devices do not collide in one bucket
                kpi = f"{kpi_name}_{item_id}" if item_id else kpi_name
                col = f"{svc}_{kpi}"
                for ci, (w0, _inj, w1) in windows.matches(ts):
                    if w0 <= ts <= w1:
                        b = int((ts - w0) // BIN_S)
                        m_bins[ci][col][b].append(val)
                        cands_per_case[ci].add(svc)

    pre_traces: list[deque[tuple[str, str, str | None, str, str, float, float, Any]]] = [
        deque(maxlen=PRE_TRACE_CAP) for _ in cases
    ]
    post_traces: list[list[tuple[str, str, str | None, str, str, float, float, Any]]] = [[] for _ in cases]
    if has_trace:
        with t_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                try:
                    ts_ms = float(row["startTime"])
                    ts = ts_ms / 1000.0 if ts_ms > 1e12 else ts_ms
                    dur_us = float(row.get("elapsedTime") or 0.0) * 1000.0
                except (TypeError, ValueError, KeyError):
                    continue
                svc = str(row.get("cmdb_id") or "").strip()
                if not svc:
                    continue
                tid = str(row.get("traceId") or "")
                sid = str(row.get("id") or "")
                pid = str(row.get("pid") or "") or None
                op = str(row.get("serviceName") or row.get("callType") or "")
                ds_name = str(row.get("dsName") or "").strip()
                succ_raw = str(row.get("success") or "").strip().lower()
                st = 200 if succ_raw == "true" else (500 if succ_raw == "false" else None)

                item = (tid, sid, pid, svc, op, ts, dur_us, st)
                if include_observed_traces and not row.get("elapsedTime"):
                    item = _UnmeasuredSpan(item)
                # Historical v2 inferred a downstream span from a client peer name. Keep
                # it for the frozen comparator only: it is not measured service evidence.
                peer_item = (
                    _UnmeasuredSpan((tid, f"{sid}:peer", sid, ds_name, op, ts, dur_us, st))
                    if (ds_name and ds_name != svc and ds_name.lower() != "null")
                    else None
                )
                for ci, (w0, inj, w1) in windows.matches(ts):
                    if w0 <= ts < inj:
                        pre_traces[ci].append(item)
                        cands_per_case[ci].add(svc)
                        if peer_item is not None:
                            pre_traces[ci].append(peer_item)
                            cands_per_case[ci].add(ds_name)
                    elif inj <= ts <= w1 and len(post_traces[ci]) < POST_TRACE_CAP:
                        post_traces[ci].append(item)
                        cands_per_case[ci].add(svc)
                        if peer_item is not None:
                            post_traces[ci].append(peer_item)
                            cands_per_case[ci].add(ds_name)

    pre_bins = PRE_S // BIN_S
    tot_bins = (PRE_S + POST_S) // BIN_S
    built = []
    for ci, c in enumerate(cases):
        series: dict[str, tuple[list[float], list[float]]] = {}
        for col, bmap in m_bins[ci].items():
            pre_vals = [sum(bmap[b]) / len(bmap[b]) for b in range(pre_bins) if b in bmap]
            post_vals = [sum(bmap[b]) / len(bmap[b]) for b in range(pre_bins, tot_bins) if b in bmap]
            if len(pre_vals) >= 5 and len(post_vals) >= 5:
                series[col] = (pre_vals, post_vals)
        cands = sorted(cands_per_case[ci])
        cand_set = set(cands)
        combined_traces = list(pre_traces[ci]) + post_traces[ci]
        trace_v2 = extract_enriched_trace_features(combined_traces, inject_time=c["inject_time"], candidate_services=cand_set) if combined_traces else None
        built.append({
            **c,
            "candidates": cands,
            "series": series,
            "log_v2": None,
            **({"observed_trace": extract_observed_trace_features(
                (r for r in combined_traces if not isinstance(r, _UnmeasuredSpan)),
                inject_time=c["inject_time"], candidate_services=cand_set,
            )} if include_observed_traces else {}),
            "trace_v2": trace_v2,
            "telemetry_counts": {
                "metric_series": len(series),
                "pre_logs": 0,
                "post_logs": 0,
                "pre_traces": len(pre_traces[ci]),
                "post_traces": len(post_traces[ci]),
            },
        })
    return built, file_shas


def _classify_miss_cause(rec: dict[str, Any]) -> str:
    """Classify an OpenRCA localization miss into Section 8.1 architectural limitation taxonomy."""
    if not rec["in_candidates"]:
        return "missing_telemetry"
    rank = rec.get("rank")
    tc = rec.get("telemetry_counts") or {}
    if tc.get("post_traces", 0) == 0 and tc.get("post_logs", 0) == 0:
        return "missing_contextual_information"
    if rank is not None and rank <= 3:
        if rec["confidence"] >= 0.85:
            return "incorrect_uncertainty_calibration"
        return "incorrect_service_prioritization"
    if "network" in rec["fault"].lower() or "latency" in rec["fault"].lower():
        return "causal_direction_ambiguity"
    if rec["system"] == "Telecom":
        return "confounding_workload_changes"
    return "insufficient_metric_granularity"


def _score_recs(recs: list[dict[str, Any]]) -> dict[str, Any]:
    n = max(1, len(recs))
    t1 = sum(1 for r in recs if r["rank"] == 1)
    t3 = sum(1 for r in recs if r["rank"] is not None and r["rank"] <= 3)
    t5 = sum(1 for r in recs if r["rank"] is not None and r["rank"] <= 5)
    recall = sum(1 for r in recs if r["in_candidates"])
    mrr = sum(1.0 / r["rank"] for r in recs if r["rank"] is not None) / n
    conf_wrong = sum(1 for r in recs if r["rank"] != 1 and r["confidence"] >= 0.80)
    by_sys: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_fault: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in recs:
        by_sys[r["system"]].append(r)
        by_fault[r["fault"]].append(r)

    def _agg(sub: list[dict[str, Any]]) -> dict[str, Any]:
        m = max(1, len(sub))
        return {
            "cases": len(sub),
            "top1_hits": sum(1 for x in sub if x["rank"] == 1),
            "top1": round(sum(1 for x in sub if x["rank"] == 1) / m, 4),
            "top3": round(sum(1 for x in sub if x["rank"] is not None and x["rank"] <= 3) / m, 4),
            "top5": round(sum(1 for x in sub if x["rank"] is not None and x["rank"] <= 5) / m, 4),
            "mrr": round(sum(1.0 / x["rank"] for x in sub if x["rank"] is not None) / m, 4),
            "confident_incorrect_count": sum(1 for x in sub if x["rank"] != 1 and x["confidence"] >= 0.80),
        }

    return {
        "cases": len(recs),
        "oracle_independent_candidate_recall": round(recall / n, 4),
        "top1_hits": t1,
        "top1": round(t1 / n, 4),
        "top3": round(t3 / n, 4),
        "top5": round(t5 / n, 4),
        "mrr": round(mrr, 4),
        "confident_incorrect_count": conf_wrong,
        "confident_incorrect_rate": round(conf_wrong / n, 4),
        "by_system": {k: _agg(v) for k, v in sorted(by_sys.items())},
        "by_fault": {k: _agg(v) for k, v in sorted(by_fault.items())},
    }


def run_openrca_evaluation(
    dates: list[tuple[str, str]],
    *,
    write_outputs: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    configs: dict[str, CausalEngineConfig] = {
        "metrics_only_incumbent": CausalEngineConfig(
            enable_v2_features=False,
            use_logs_and_traces=False,
            use_topology=False,
        ),
        "omega_ix_causal_v2": CausalEngineConfig(),
        "omega_x_causal_v3": CausalEngineConfig.omega_x_v3(),
        "omega_xi_causal_v4": CausalEngineConfig.omega_xi_v4(),
    }
    results_by_engine: dict[str, list[dict[str, Any]]] = {k: [] for k in configs}
    file_hashes: dict[str, Any] = {}

    tmp_root = Path(tempfile.mkdtemp(prefix="opsblaze_omega_xi_openrca_"))
    try:
        for system, date_str in dates:
            date_t0 = time.perf_counter()
            raw_cases, rec_sha = _load_records_for_date(system, date_str, tmp_root)
            file_hashes[f"{system}/record.csv"] = rec_sha
            if not raw_cases:
                continue
            date_dir = tmp_root / f"{system}_{date_str}"
            date_dir.mkdir(parents=True, exist_ok=True)
            try:
                if system == "Bank":
                    built_cases, shas = _extract_bank_date_cases(date_str, raw_cases, date_dir)
                else:
                    built_cases, shas = _extract_telecom_date_cases(date_str, raw_cases, date_dir)
                file_hashes[f"{system}/{date_str}"] = shas

                for case in built_cases:
                    cands = case["candidates"]
                    root = case["root"]
                    in_cands = root in cands
                    for eng_name, cfg in configs.items():
                        out = rank_causal_case(
                            candidates=cands,
                            series_by_column=case["series"],
                            log_v2=case["log_v2"] if cfg.use_logs_and_traces else None,
                            trace_v2=case["trace_v2"] if cfg.use_logs_and_traces else None,
                            config=cfg,
                        )
                        ranking = out["ranking"]
                        rank = (ranking.index(root) + 1) if root in ranking else None
                        results_by_engine[eng_name].append({
                            "case_id": case["case_id"],
                            "system": system,
                            "date": date_str,
                            "fault": case["fault"],
                            "root": root,
                            "in_candidates": in_cands,
                            "candidate_count": len(cands),
                            "top1": ranking[0] if ranking else None,
                            "top3": ranking[:3],
                            "rank": rank,
                            "confidence": round(float(out.get("confidence", 0.0)), 4),
                            "abstain": bool(out.get("abstain", False)),
                            "fusion_mode": out.get("fusion_mode"),
                            "telemetry_counts": case["telemetry_counts"],
                        })
                print(
                    f"[OpenRCA] {system} {date_str}: {len(built_cases)} cases in {time.perf_counter() - date_t0:.1f}s | "
                    f"v2={sum(1 for r in results_by_engine['omega_ix_causal_v2'] if r['date']==date_str and r['rank']==1)}/{len(built_cases)}, "
                    f"v4={sum(1 for r in results_by_engine['omega_xi_causal_v4'] if r['date']==date_str and r['rank']==1)}/{len(built_cases)}",
                    flush=True,
                )
            finally:
                shutil.rmtree(date_dir, ignore_errors=True)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    summary_by_engine = {eng: _score_recs(recs) for eng, recs in results_by_engine.items()}

    # Build Section 8.1 Miss Ledger comparing historical OMEGA IX/X misses vs OMEGA XI v4
    omega_ix_baseline = json.loads(OMEGA_IX_BASELINE_PATH.read_text(encoding="utf-8")) if OMEGA_IX_BASELINE_PATH.exists() else {}
    v4_recs = results_by_engine["omega_xi_causal_v4"]
    v4_misses = []
    miss_taxonomy_counts: dict[str, int] = defaultdict(int)
    for r in v4_recs:
        if r["rank"] != 1:
            cat = _classify_miss_cause(r)
            miss_taxonomy_counts[cat] += 1
            v4_misses.append({
                "case_id": r["case_id"],
                "system": r["system"],
                "date": r["date"],
                "fault": r["fault"],
                "expected_root": r["root"],
                "predicted_top1": r["top1"],
                "predicted_top3": r["top3"],
                "actual_rank": r["rank"],
                "confidence": r["confidence"],
                "in_candidates": r["in_candidates"],
                "failure_category": cat,
            })

    historical_misses = []
    hist_taxonomy: dict[str, int] = defaultdict(int)
    for r in (omega_ix_baseline.get("per_case_causal_v2") or []):
        if r.get("rank") != 1:
            cat = _classify_miss_cause({
                "in_candidates": r.get("in_candidates", True),
                "rank": r.get("rank"),
                "confidence": r.get("confidence", 0.0),
                "fault": r.get("fault", ""),
                "system": r.get("system", ""),
                "telemetry_counts": {},
            })
            hist_taxonomy[cat] += 1
            historical_misses.append({
                "case_id": r.get("case_id"),
                "system": r.get("system"),
                "fault": r.get("fault"),
                "expected_root": r.get("root"),
                "predicted_top1": r.get("top1"),
                "actual_rank": r.get("rank"),
                "confidence": r.get("confidence"),
                "failure_category": cat,
            })

    miss_ledger = {
        "schema_version": "titan-omega-xi-causal-miss-ledger-v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "git_sha": _git_sha(),
        "omega_ix_x_historical_baseline": {
            "total_cases": 43,
            "top1_hits": 9,
            "misses_count": len(historical_misses),
            "failure_taxonomy_counts": dict(sorted(hist_taxonomy.items())),
            "misses": historical_misses,
        },
        "omega_xi_v4_current": {
            "total_cases": len(v4_recs),
            "top1_hits": summary_by_engine["omega_xi_causal_v4"]["top1_hits"],
            "misses_count": len(v4_misses),
            "failure_taxonomy_counts": dict(sorted(miss_taxonomy_counts.items())),
            "misses": v4_misses,
        },
    }

    v2_t1 = summary_by_engine["omega_ix_causal_v2"]["top1"]
    v4_t1 = summary_by_engine["omega_xi_causal_v4"]["top1"]
    eval_report = {
        "schema_version": "titan-omega-xi-causal-evaluation-v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "git_sha": _git_sha(),
        "evaluation_population": "Population G — Historical OpenRCA Operational Causal Evaluation (EXPOSED RESEARCH DATA, NOT UNSEEN)",
        "zero_hardcoded_service_names": True,
        "dates_evaluated": [f"{s}/{d}" for s, d in dates],
        "duration_seconds": round(time.perf_counter() - t0, 2),
        "dataset_file_sha256": file_hashes,
        "frozen_omega_ix_x_baseline": {
            "combined_top1": 0.2093,
            "combined_hits": "9/43",
            "bank_hits": "7/27",
            "telecom_hits": "2/16",
        },
        "engines": summary_by_engine,
        "before_vs_after": {
            "baseline_reported_top1": 0.2093,
            "omega_ix_v2_reproduced_with_fixed_loader_top1": v2_t1,
            "omega_xi_v4_top1": v4_t1,
            "delta_vs_frozen_baseline": round(v4_t1 - 0.2093, 4),
            "meets_40pct_milestone": v4_t1 >= 0.40,
            "meets_60pct_stretch": v4_t1 >= 0.60,
        },
        "per_case_omega_xi_v4": v4_recs,
    }

    if write_outputs:
        OUT_MISS.parent.mkdir(parents=True, exist_ok=True)
        OUT_MISS.write_text(json.dumps(miss_ledger, indent=2) + "\n", encoding="utf-8")
        OUT_EVAL.write_text(json.dumps(eval_report, indent=2) + "\n", encoding="utf-8")
    return eval_report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run TITAN OMEGA XI OpenRCA causal evaluation.")
    parser.add_argument(
        "--dates",
        nargs="*",
        help="Optional System:Date subset (e.g., Bank:2021_03_06 Telecom:2020_04_11). Default: all 5 dates (43 cases).",
    )
    parser.add_argument("--no-write", action="store_true", help="Do not overwrite docs/engineering artifacts.")
    args = parser.parse_args()

    if args.dates:
        dates = []
        for item in args.dates:
            sys_name, d = item.split(":", 1)
            dates.append((sys_name, d))
    else:
        dates = list(DEFAULT_DATES)

    report = run_openrca_evaluation(dates, write_outputs=not args.no_write)
    print(json.dumps(report["before_vs_after"], indent=2))
    print("BY SYSTEM (v4):", json.dumps(report["engines"]["omega_xi_causal_v4"]["by_system"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
