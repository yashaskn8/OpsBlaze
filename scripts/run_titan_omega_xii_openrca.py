"""TITAN OMEGA XII Workstream 3: OpenRCA 43-Case Causal RCA v5 vs OMEGA XI v4 vs 8 Published Baselines.

Evaluates ALL 43 real OpenRCA enterprise cases (Bank 27 + Telecom 16 — EXPOSED RESEARCH DATA,
zero hardcoded service names) comparing:
- metrics_only_incumbent
- omega_xi_causal_v4 (frozen OMEGA XI baseline: 15/43 = 34.88%)
- omega_xii_causal_v5 (fleet-peer KPI-family specificity + SNR-gated dual-horizon onset)
- 8 documented local research baseline reproductions:
  BARO-repro, CIRCA-repro, RCD-repro, MicroRCA-repro, MicroRank-repro, TraceRCA-repro, TORAI-repro, PDiagnose-repro
- Modality fusion ablations (metrics_only, logs_only, traces_only, metrics+logs, metrics+traces, logs+traces, full_multimodal)

Writes:
- `docs/engineering/TITAN_OMEGA_XII_RCA_COMPARISON.json`
- `docs/engineering/TITAN_OMEGA_XII_CAUSAL_FAILURE_TAXONOMY.json`
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case  # noqa: E402
from backend.evaluation.rca_research_baselines import (  # noqa: E402
    baro_repro,
    circa_repro,
    microrank_repro,
    microrca_repro,
    pdiagnose_repro,
    rcd_repro,
    torai_repro,
    tracerca_repro,
)
from scripts.run_titan_omega_xi_openrca import (  # noqa: E402
    DEFAULT_DATES,
    _extract_bank_date_cases,
    _extract_telecom_date_cases,
    _load_records_for_date,
    _score_recs,
)

DOCS = ROOT / "docs" / "engineering"
OUT_RCA = DOCS / "TITAN_OMEGA_XII_RCA_COMPARISON.json"
OUT_TAX = DOCS / "TITAN_OMEGA_XII_CAUSAL_FAILURE_TAXONOMY.json"


def _git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "unknown"


def _classify_failure_section12(rec: dict[str, Any]) -> str:
    if not rec["in_candidates"]:
        return "candidate_generation_failure"
    fault = str(rec.get("fault") or "").lower()
    sys_name = str(rec.get("system") or "")
    rank = rec.get("rank")
    tc = rec.get("telemetry_counts") or {}
    if tc.get("post_traces", 0) == 0 and tc.get("post_logs", 0) == 0:
        return "missing_trace_context"
    if sys_name == "Telecom" and "cpu" in fault:
        return "host_versus_container_granularity_mismatch"
    if "network" in fault or "latency" in fault or "delay" in fault:
        return "propagated_symptom_misattribution"
    if rank is not None and rank <= 3:
        return "weak_metric_discrimination"
    if sys_name == "Telecom":
        return "shared_infrastructure_confounding"
    return "temporal_resolution_limitation"


def _record_ranking(case: dict[str, Any], ranking: list[str], *, confidence: float = 0.5, abstain: bool = False) -> dict[str, Any]:
    root = case["root"]
    cands = case["candidates"]
    rank = (ranking.index(root) + 1) if root in ranking else None
    return {
        "case_id": case["case_id"],
        "system": case["system"],
        "date": case["date"],
        "fault": case["fault"],
        "root": root,
        "in_candidates": root in cands,
        "candidate_count": len(cands),
        "top1": ranking[0] if ranking else None,
        "top3": ranking[:3],
        "rank": rank,
        "confidence": round(float(confidence), 4),
        "abstain": abstain,
        "telemetry_counts": case["telemetry_counts"],
    }


def run_omega_xii_openrca(dates: list[tuple[str, str]], *, write_outputs: bool = True) -> dict[str, Any]:
    t0 = time.perf_counter()
    engines_recs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    modality_recs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    file_hashes: dict[str, Any] = {}

    cfg_inc = CausalEngineConfig(enable_v2_features=False, use_logs_and_traces=False, use_topology=False)
    cfg_v4 = CausalEngineConfig.omega_xi_v4()
    cfg_v5 = CausalEngineConfig.omega_xii_v5()
    cfg_v5_m = CausalEngineConfig(
        enable_v2_features=True, use_logs_and_traces=False, use_topology=False,
        enable_kpi_specificity_normalization=True, enable_coarse_bin_onset=True,
        enable_trend_detrended_shift=True, enable_boundary_step_contrast=True,
        enable_peer_kpi_specificity=True,
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="opsblaze_omega_xii_openrca_"))
    try:
        for system, date_str in dates:
            raw_cases, rec_sha = _load_records_for_date(system, date_str, tmp_root)
            file_hashes[f"{system}/record.csv"] = rec_sha
            if not raw_cases:
                continue
            date_dir = tmp_root / f"{system}_{date_str}"
            date_dir.mkdir(parents=True, exist_ok=True)
            try:
                if system == "Bank":
                    built, shas = _extract_bank_date_cases(date_str, raw_cases, date_dir)
                else:
                    built, shas = _extract_telecom_date_cases(date_str, raw_cases, date_dir)
                file_hashes[f"{system}/{date_str}"] = shas

                for case in built:
                    cands = case["candidates"]
                    ser = case["series"]
                    lv2 = case["log_v2"]
                    tv2 = case["trace_v2"]
                    edges = (tv2 or {}).get("edges") or []

                    # OpsBlaze engines
                    o_inc = rank_causal_case(candidates=cands, series_by_column=ser, config=cfg_inc)
                    o_v4 = rank_causal_case(candidates=cands, series_by_column=ser, log_v2=lv2, trace_v2=tv2, config=cfg_v4)
                    o_v5 = rank_causal_case(candidates=cands, series_by_column=ser, log_v2=lv2, trace_v2=tv2, config=cfg_v5)
                    engines_recs["metrics_only_incumbent"].append(_record_ranking(case, o_inc["ranking"], confidence=o_inc["confidence"], abstain=o_inc["abstain"]))
                    engines_recs["omega_xi_causal_v4"].append(_record_ranking(case, o_v4["ranking"], confidence=o_v4["confidence"], abstain=o_v4["abstain"]))
                    engines_recs["omega_xii_causal_v5"].append(_record_ranking(case, o_v5["ranking"], confidence=o_v5["confidence"], abstain=o_v5["abstain"]))

                    # All 8 published research baseline reproductions
                    engines_recs["baro_repro"].append(_record_ranking(case, baro_repro(cands, ser)))
                    engines_recs["circa_repro"].append(_record_ranking(case, circa_repro(cands, ser, edges)))
                    engines_recs["rcd_repro"].append(_record_ranking(case, rcd_repro(cands, ser)))
                    engines_recs["microrca_repro"].append(_record_ranking(case, microrca_repro(cands, ser, edges)))
                    engines_recs["microrank_repro"].append(_record_ranking(case, microrank_repro(cands, tv2)))
                    engines_recs["tracerca_repro"].append(_record_ranking(case, tracerca_repro(cands, tv2)))
                    engines_recs["torai_repro"].append(_record_ranking(case, torai_repro(cands, ser, lv2, tv2)))
                    engines_recs["pdiagnose_repro"].append(_record_ranking(case, pdiagnose_repro(cands, ser, lv2, tv2)))

                    # Section 14 modality fusion ablations (all 7 combinations!)
                    o_m = rank_causal_case(candidates=cands, series_by_column=ser, config=cfg_v5_m)
                    o_l = rank_causal_case(candidates=cands, series_by_column={}, log_v2=lv2, config=cfg_v5)
                    o_t = rank_causal_case(candidates=cands, series_by_column={}, trace_v2=tv2, config=cfg_v5)
                    o_ml = rank_causal_case(candidates=cands, series_by_column=ser, log_v2=lv2, config=cfg_v5)
                    o_mt = rank_causal_case(candidates=cands, series_by_column=ser, trace_v2=tv2, config=cfg_v5)
                    o_lt = rank_causal_case(candidates=cands, series_by_column={}, log_v2=lv2, trace_v2=tv2, config=cfg_v5)
                    modality_recs["metrics_only"].append(_record_ranking(case, o_m["ranking"], confidence=o_m["confidence"]))
                    modality_recs["logs_only"].append(_record_ranking(case, o_l["ranking"], confidence=o_l["confidence"]))
                    modality_recs["traces_only"].append(_record_ranking(case, o_t["ranking"], confidence=o_t["confidence"]))
                    modality_recs["metrics_plus_logs"].append(_record_ranking(case, o_ml["ranking"], confidence=o_ml["confidence"]))
                    modality_recs["metrics_plus_traces"].append(_record_ranking(case, o_mt["ranking"], confidence=o_mt["confidence"]))
                    modality_recs["logs_plus_traces"].append(_record_ranking(case, o_lt["ranking"], confidence=o_lt["confidence"]))
                    modality_recs["complete_multimodal"].append(_record_ranking(case, o_v5["ranking"], confidence=o_v5["confidence"]))

                print(
                    f"[OMEGA XII OpenRCA] {system} {date_str}: {len(built)} cases | "
                    f"v4={sum(1 for r in engines_recs['omega_xi_causal_v4'] if r['date']==date_str and r['rank']==1)}/{len(built)}, "
                    f"v5={sum(1 for r in engines_recs['omega_xii_causal_v5'] if r['date']==date_str and r['rank']==1)}/{len(built)}, "
                    f"rcd={sum(1 for r in engines_recs['rcd_repro'] if r['date']==date_str and r['rank']==1)}/{len(built)}",
                    flush=True,
                )
            finally:
                shutil.rmtree(date_dir, ignore_errors=True)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    summary_engines = {k: _score_recs(v) for k, v in engines_recs.items()}
    summary_modalities = {k: _score_recs(v) for k, v in modality_recs.items()}

    v5_misses = []
    tax_counts: dict[str, int] = defaultdict(int)
    for r in engines_recs["omega_xii_causal_v5"]:
        if r["rank"] != 1:
            cat = _classify_failure_section12(r)
            tax_counts[cat] += 1
            v5_misses.append({
                "case_id": r["case_id"], "system": r["system"], "date": r["date"],
                "fault": r["fault"], "expected_root": r["root"],
                "predicted_top1": r["top1"], "predicted_top3": r["top3"],
                "actual_rank": r["rank"], "confidence": r["confidence"],
                "failure_category": cat,
            })

    v4_t1 = summary_engines["omega_xi_causal_v4"]["top1"]
    v5_t1 = summary_engines["omega_xii_causal_v5"]["top1"]

    comparison = {
        "schema_version": "titan-omega-xii-rca-comparison-v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "git_sha": _git_sha(),
        "population_label": "EXPOSED RESEARCH DATA — OpenRCA Bank (27) + Telecom (16) = 43 cases (NOT unseen)",
        "zero_hardcoded_service_names": True,
        "duration_seconds": round(time.perf_counter() - t0, 2),
        "dataset_file_sha256": file_hashes,
        "omega_xi_v4_vs_omega_xii_v5": {
            "v4_top1": v4_t1,
            "v5_top1": v5_t1,
            "delta_top1": round(v5_t1 - v4_t1, 4),
            "v4_mrr": summary_engines["omega_xi_causal_v4"]["mrr"],
            "v5_mrr": summary_engines["omega_xii_causal_v5"]["mrr"],
            "v5_confident_incorrect": summary_engines["omega_xii_causal_v5"]["confident_incorrect_count"],
        },
        "engines_and_research_baselines": summary_engines,
        "modality_fusion_ablations": summary_modalities,
        "per_case_omega_xii_v5": engines_recs["omega_xii_causal_v5"],
    }
    taxonomy = {
        "schema_version": "titan-omega-xii-causal-failure-taxonomy-v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "total_cases": len(engines_recs["omega_xii_causal_v5"]),
        "v5_top1_hits": summary_engines["omega_xii_causal_v5"]["top1_hits"],
        "v5_misses_count": len(v5_misses),
        "failure_taxonomy_counts": dict(sorted(tax_counts.items())),
        "misses": v5_misses,
    }
    if write_outputs:
        DOCS.mkdir(parents=True, exist_ok=True)
        OUT_RCA.write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
        OUT_TAX.write_text(json.dumps(taxonomy, indent=2) + "\n", encoding="utf-8")
    return comparison


def main() -> int:
    parser = argparse.ArgumentParser(description="Run TITAN OMEGA XII OpenRCA v5 vs 8-baseline evaluation.")
    parser.add_argument("--dates", nargs="*", help="Optional System:Date subset.")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()
    dates = [tuple(x.split(":", 1)) for x in args.dates] if args.dates else list(DEFAULT_DATES)
    res = run_omega_xii_openrca(dates, write_outputs=not args.no_write)
    print(json.dumps(res["omega_xi_v4_vs_omega_xii_v5"], indent=2))
    print("ALL ENGINES:", json.dumps({k: {"t1": v["top1"], "t3": v["top3"], "mrr": v["mrr"]} for k, v in res["engines_and_research_baselines"].items()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
