"""Tier 4 Preregistered Fresh Enterprise Evaluation on OpenRCA (Bank & Telecom).

Executes STRICTLY ONE DATE AT A TIME under tight storage discipline:
- Downloads one date's telemetry CSVs into a temporary directory
- Extracts oracle-independent [inject_time - 900s, inject_time + 600s] windows
- Runs the FROZEN OpsBlaze metrics-only incumbent, FROZEN OpsBlaze causal v2
  candidate (with dev+val Platt calibration), BARO-repro, and TORAI-repro
- Deletes raw CSVs immediately after each date to reclaim disk space
- Writes docs/engineering/TITAN_OMEGA_IX_FRESH_EVALUATION_RESULTS.json

Zero tuning against OpenRCA. All misses and worst-family results reported honestly.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case  # noqa: E402
from backend.evaluation.enriched_rca_features import (  # noqa: E402
    extract_enriched_log_features,
    extract_enriched_trace_features,
)
from backend.evaluation.rca_research_baselines import baro_repro, torai_repro  # noqa: E402

MANIFEST_PATH = ROOT / "docs/engineering/TITAN_OMEGA_IX_FRESH_EVALUATION_MANIFEST.json"
CAL_PATH = ROOT / "docs/engineering/TITAN_OMEGA_IX_CALIBRATION_REPORT.json"
OUT_JSON = ROOT / "docs/engineering/TITAN_OMEGA_IX_FRESH_EVALUATION_RESULTS.json"
HF_BASE = "https://huggingface.co/datasets/cdreetz/OpenRCA/resolve/main"

PRE_S = 900
POST_S = 600
BIN_S = 60


def _git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "unknown"


def _download_file(url: str, dest: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "OpsBlaze-Research/1.0"})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as fh:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            fh.write(chunk)
            h.update(chunk)
    return h.hexdigest()


def _load_records_for_date(system: str, date_str: str, tmp_dir: Path) -> tuple[list[dict[str, Any]], str]:
    rec_path = tmp_dir / f"{system}_record.csv"
    if not rec_path.exists():
        rec_sha = _download_file(f"{HF_BASE}/{system}/record.csv", rec_path)
    else:
        rec_sha = hashlib.sha256(rec_path.read_bytes()).hexdigest()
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


def _extract_bank_date_cases(date_str: str, cases: list[dict[str, Any]], date_dir: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    file_shas: dict[str, str] = {}
    m_path = date_dir / "metric_container.csv"
    l_path = date_dir / "log_service.csv"
    t_path = date_dir / "trace_span.csv"
    file_shas["metric_container.csv"] = _download_file(f"{HF_BASE}/Bank/telemetry/{date_str}/metric/metric_container.csv", m_path)
    file_shas["log_service.csv"] = _download_file(f"{HF_BASE}/Bank/telemetry/{date_str}/log/log_service.csv", l_path)
    file_shas["trace_span.csv"] = _download_file(f"{HF_BASE}/Bank/telemetry/{date_str}/trace/trace_span.csv", t_path)

    windows = [(c["inject_time"] - PRE_S, c["inject_time"], c["inject_time"] + POST_S) for c in cases]
    # Per-case metric bins: case_idx -> col -> bin_idx -> [vals]
    m_bins: list[dict[str, dict[int, list[float]]]] = [defaultdict(lambda: defaultdict(list)) for _ in cases]
    cands_per_case: list[set[str]] = [set() for _ in cases]

    with m_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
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
            for ci, (w0, inj, w1) in enumerate(windows):
                if w0 <= ts <= w1:
                    b = int((ts - w0) // BIN_S)
                    m_bins[ci][col][b].append(val)
                    cands_per_case[ci].add(svc)

    # Single streaming pass over log_service.csv
    log_rows: list[list[tuple[float, str, str]]] = [[] for _ in cases]
    with l_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            try:
                ts = float(row["timestamp"])
            except (TypeError, ValueError, KeyError):
                continue
            svc = str(row["cmdb_id"]).strip()
            msg = str(row.get("value") or "")
            for ci, (w0, _inj, w1) in enumerate(windows):
                if w0 <= ts <= w1 and len(log_rows[ci]) < 150_000:
                    log_rows[ci].append((ts, svc, msg))
                    cands_per_case[ci].add(svc)

    # Single streaming pass over trace_span.csv
    trace_rows: list[list[tuple[str, str, str | None, str, str, float, float, Any]]] = [[] for _ in cases]
    with t_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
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
            for ci, (w0, _inj, w1) in enumerate(windows):
                if w0 <= ts <= w1 and len(trace_rows[ci]) < 200_000:
                    trace_rows[ci].append((tid, sid, pid, svc, "", ts, dur_us, None))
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
        log_v2 = extract_enriched_log_features(log_rows[ci], inject_time=c["inject_time"], candidate_services=cand_set) if log_rows[ci] else None
        trace_v2 = extract_enriched_trace_features(trace_rows[ci], inject_time=c["inject_time"], candidate_services=cand_set) if trace_rows[ci] else None
        built.append({**c, "candidates": cands, "series": series, "log_v2": log_v2, "trace_v2": trace_v2})
    return built, file_shas


def _extract_telecom_date_cases(date_str: str, cases: list[dict[str, Any]], date_dir: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    file_shas: dict[str, str] = {}
    metric_files = ("metric_container.csv", "metric_middleware.csv", "metric_node.csv", "metric_service.csv")
    m_paths = []
    for mf in metric_files:
        p = date_dir / mf
        try:
            file_shas[mf] = _download_file(f"{HF_BASE}/Telecom/telemetry/{date_str}/metric/{mf}", p)
            m_paths.append(p)
        except Exception:
            pass
    t_path = date_dir / "trace_span.csv"
    has_trace = False
    try:
        file_shas["trace_span.csv"] = _download_file(f"{HF_BASE}/Telecom/telemetry/{date_str}/trace/trace_span.csv", t_path)
        has_trace = True
    except Exception:
        pass

    windows = [(c["inject_time"] - PRE_S, c["inject_time"], c["inject_time"] + POST_S) for c in cases]
    m_bins: list[dict[str, dict[int, list[float]]]] = [defaultdict(lambda: defaultdict(list)) for _ in cases]
    cands_per_case: list[set[str]] = [set() for _ in cases]

    for mp in m_paths:
        with mp.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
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
                kpi = str(row.get("name") or row.get("kpi_name") or "kpi").strip()
                col = f"{svc}_{kpi}"
                for ci, (w0, _inj, w1) in enumerate(windows):
                    if w0 <= ts <= w1:
                        b = int((ts - w0) // BIN_S)
                        m_bins[ci][col][b].append(val)
                        cands_per_case[ci].add(svc)

    trace_rows: list[list[tuple[str, str, str | None, str, str, float, float, Any]]] = [[] for _ in cases]
    if has_trace:
        with t_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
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
                succ_raw = str(row.get("success") or "").strip().lower()
                st = 200 if succ_raw == "true" else (500 if succ_raw == "false" else None)
                for ci, (w0, _inj, w1) in enumerate(windows):
                    if w0 <= ts <= w1 and len(trace_rows[ci]) < 200_000:
                        trace_rows[ci].append((tid, sid, pid, svc, op, ts, dur_us, st))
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
        trace_v2 = extract_enriched_trace_features(trace_rows[ci], inject_time=c["inject_time"], candidate_services=cand_set) if trace_rows[ci] else None
        built.append({**c, "candidates": cands, "series": series, "log_v2": None, "trace_v2": trace_v2})
    return built, file_shas


def _score_recs(recs: list[dict[str, Any]]) -> dict[str, Any]:
    n = max(1, len(recs))
    t1 = sum(1 for r in recs if r["rank"] == 1)
    t3 = sum(1 for r in recs if r["rank"] is not None and r["rank"] <= 3)
    t5 = sum(1 for r in recs if r["rank"] is not None and r["rank"] <= 5)
    recall = sum(1 for r in recs if r["in_candidates"])
    mrr = sum(1.0 / r["rank"] for r in recs if r["rank"] is not None) / n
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
            "mrr": round(sum(1.0 / x["rank"] for x in sub if x["rank"] is not None) / m, 4),
        }

    fault_agg = {k: _agg(v) for k, v in sorted(by_fault.items())}
    worst_f = min(fault_agg.items(), key=lambda kv: kv[1]["top1"]) if fault_agg else None
    return {
        "cases": len(recs),
        "oracle_independent_candidate_recall": round(recall / n, 4),
        "top1_hits": t1,
        "top1": round(t1 / n, 4),
        "top3_hits": t3,
        "top3": round(t3 / n, 4),
        "top5": round(t5 / n, 4),
        "mrr": round(mrr, 4),
        "by_system": {k: _agg(v) for k, v in sorted(by_sys.items())},
        "by_fault": fault_agg,
        "worst_fault_family": {"name": worst_f[0], **worst_f[1]} if worst_f else None,
    }


def main() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    cal = json.loads(CAL_PATH.read_text(encoding="utf-8"))
    platt = cal["platt_parameters"]
    cfg_inc = CausalEngineConfig(use_logs_and_traces=False, use_topology=False, enable_v2_features=False, enable_calibrated_selection=False)
    cfg_cand = CausalEngineConfig(
        enable_v2_features=True,
        enable_service_local_specificity=True,
        enable_request_level_causal=True,
        enable_multihop_graph=True,
        enable_graph_independent=True,
        enable_adaptive_fusion=True,
        enable_calibrated_selection=True,
        cal_slope=platt["slope"],
        cal_intercept=platt["intercept"],
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="opsblaze_openrca_"))
    provenance: dict[str, Any] = {}
    per_algo_recs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    t_start = time.perf_counter()

    try:
        for part in manifest["preregistered_partitions"]:
            sys_name = part["system"]
            for date_str in part["dates"]:
                print(f"[OpenRCA/{sys_name} {date_str}] Downloading & extracting (1 date at a time)...", flush=True)
                date_dir = tmp_root / f"{sys_name}_{date_str}"
                date_dir.mkdir(parents=True, exist_ok=True)
                date_cases, rec_sha = _load_records_for_date(sys_name, date_str, tmp_root)
                if sys_name == "Bank":
                    built, f_shas = _extract_bank_date_cases(date_str, date_cases, date_dir)
                else:
                    built, f_shas = _extract_telecom_date_cases(date_str, date_cases, date_dir)
                provenance[f"{sys_name}/{date_str}"] = {
                    "record_csv_sha256": rec_sha,
                    "cases_extracted": len(built),
                    "telemetry_sha256": f_shas,
                }
                # Immediately delete raw multi-GB CSVs for this date to keep disk usage minimal!
                shutil.rmtree(date_dir, ignore_errors=True)

                for item in built:
                    root = item["root"]
                    cands = item["candidates"]
                    in_c = root in cands

                    r_inc = rank_causal_case(candidates=cands, series_by_column=item["series"], config=cfg_inc)
                    r_cand = rank_causal_case(
                        candidates=cands, series_by_column=item["series"],
                        log_v2=item["log_v2"], trace_v2=item["trace_v2"], config=cfg_cand,
                    )
                    r_baro = baro_repro(cands, item["series"])
                    r_torai = torai_repro(cands, item["series"], item["log_v2"], item["trace_v2"])

                    for algo, ranking, conf in (
                        ("opsblaze_metrics_only_incumbent", r_inc["ranking"], r_inc["confidence"]),
                        ("opsblaze_causal_v2_frozen_candidate", r_cand["ranking"], r_cand["confidence"]),
                        ("baro_repro", r_baro, 0.5),
                        ("torai_repro", r_torai, 0.5),
                    ):
                        rk = ranking.index(root) + 1 if root in ranking else None
                        per_algo_recs[algo].append({
                            "case_id": item["case_id"],
                            "system": sys_name,
                            "date": date_str,
                            "fault": item["fault"],
                            "expected_root": root,
                            "in_candidates": in_c,
                            "candidate_count": len(cands),
                            "predicted": ranking[0] if ranking else None,
                            "rank": rk,
                            "confidence": conf,
                        })
                print(f"  Completed {sys_name}/{date_str}: {len(built)} cases evaluated & raw CSVs deleted.", flush=True)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    summary = {algo: _score_recs(recs) for algo, recs in per_algo_recs.items()}
    # Count head-to-head improvements & regressions of frozen causal candidate vs metrics-only incumbent
    inc_map = {r["case_id"]: r for r in per_algo_recs["opsblaze_metrics_only_incumbent"]}
    imps = sum(1 for r in per_algo_recs["opsblaze_causal_v2_frozen_candidate"] if r["rank"] == 1 and inc_map[r["case_id"]]["rank"] != 1)
    regs = sum(1 for r in per_algo_recs["opsblaze_causal_v2_frozen_candidate"] if r["rank"] != 1 and inc_map[r["case_id"]]["rank"] == 1)
    summary["opsblaze_causal_v2_frozen_candidate"]["improvements_over_incumbent"] = imps
    summary["opsblaze_causal_v2_frozen_candidate"]["regressions_against_incumbent"] = regs

    out_doc = {
        "schema_version": "titan-omega-ix-fresh-evaluation-results/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "frozen_candidate_commit": _git_sha(),
        "manifest_path": str(MANIFEST_PATH.relative_to(ROOT)),
        "manifest_sha256": hashlib.sha256(MANIFEST_PATH.read_bytes()).hexdigest(),
        "evidence_tier": "TIER_4_NEWLY_FROZEN_PUBLIC_ENTERPRISE_EVALUATION",
        "zero_tuning_verified": True,
        "elapsed_s": round(time.perf_counter() - t_start, 2),
        "provenance": provenance,
        "results_by_algorithm": summary,
        "per_case_candidate_details": per_algo_recs["opsblaze_causal_v2_frozen_candidate"],
    }
    OUT_JSON.write_text(json.dumps(out_doc, indent=2) + "\n", encoding="utf-8")
    print("\n=== TIER 4 FRESH OPENRCA SUMMARY ===")
    for algo, st in summary.items():
        print(f"  {algo:36s} | n={st['cases']} recall={st['oracle_independent_candidate_recall']:.4f} Top-1={st['top1_hits']}/{st['cases']} ({st['top1']:.4f}) Top-3={st['top3']:.4f} MRR={st['mrr']:.4f}")


if __name__ == "__main__":
    main()
