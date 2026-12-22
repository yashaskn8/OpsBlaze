"""TITAN OMEGA IX controlled RCA experiments, ablation study, baselines,
negative-transfer analysis, and probability calibration runner.

Generates:
- docs/engineering/TITAN_OMEGA_IX_RESEARCH_BASELINE_COMPARISON.json
- docs/engineering/TITAN_OMEGA_IX_CAUSAL_ENGINE_EXPERIMENTS.json
- docs/engineering/TITAN_OMEGA_IX_ABLATION_STUDY.json
- docs/engineering/TITAN_OMEGA_IX_NEGATIVE_TRANSFER_REPORT.json
- docs/engineering/TITAN_OMEGA_IX_CALIBRATION_REPORT.json

Strict anti-leakage policy:
- Probability calibrators (Platt / Isotonic) are fitted EXCLUSIVELY on `dev + val`.
- The 370-case RCAEval split and 30 RE3-TT cases are explicitly disclosed as
  REPEATEDLY_CONSULTED_HISTORICAL_BENCHMARK_NOT_UNSEEN_HOLDOUT.
- Never modifies ground-truth labels or candidate populations.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import tracemalloc
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.causal_rca_engine import (  # noqa: E402
    CausalEngineConfig,
    compute_metric_signals,
    rank_causal_case,
)
from backend.evaluation.multimodal_rca import rank_multimodal_case  # noqa: E402
from backend.evaluation.rca_research_baselines import (  # noqa: E402
    baro_repro,
    circa_repro,
    microrank_repro,
    microrca_repro,
    torai_repro,
)

FROZEN_V1 = ROOT / ".venv/opsblaze-native/eval-datasets/frozen/rcaeval"
FROZEN_V2 = ROOT / ".venv/opsblaze-native/eval-datasets/frozen/rcaeval_v2"
ENG_DIR = ROOT / "docs/engineering"


def _git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "unknown"


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _load_split_data(split: str) -> list[dict[str, Any]]:
    cases = _load_jsonl(FROZEN_V1 / f"rcaeval_{split}_cases.jsonl")
    ans_map = {a["anon_id"]: a for a in _load_jsonl(FROZEN_V1 / f"rcaeval_{split}_answers.jsonl")}
    v2_map = {r["anon_id"]: r for r in _load_jsonl(FROZEN_V2 / f"enriched_{split}.jsonl")}
    arr_dir = FROZEN_V1 / "arrays"

    loaded = []
    for c in cases:
        aid = c["anon_id"]
        ans = ans_map[aid]
        v2 = v2_map.get(aid, {})
        npz = np.load(arr_dir / Path(c["npz_file"]).name, allow_pickle=False)
        cols = [str(x) for x in npz["cols"].tolist()]
        pre_len = int(npz["pre_len"][0])
        mat = npz["data"]
        series = {
            col: (mat[:pre_len, i].astype(float).tolist(), mat[pre_len:, i].astype(float).tolist())
            for i, col in enumerate(cols)
        }
        loaded.append({
            "anon_id": aid,
            "case_id": ans["case_id"],
            "dataset": ans["dataset"],
            "fault": ans["fault"],
            "root": ans["root_cause_service"],
            "candidates": c["candidate_services"],
            "series": series,
            "precomputed_metrics": compute_metric_signals(c["candidate_services"], series),
            "log_summary": c.get("log_summary"),
            "trace_summary": c.get("trace_summary"),
            "log_v2": v2.get("log_v2"),
            "trace_v2": v2.get("trace_v2"),
        })
    return loaded


def _compute_aurc(conf_hits: list[tuple[float, int]]) -> tuple[float, list[dict[str, Any]]]:
    if not conf_hits:
        return 0.0, []
    ordered = sorted(conf_hits, key=lambda x: -x[0])
    n = len(ordered)
    cum_err = 0
    risks = []
    for i, (_, hit) in enumerate(ordered, 1):
        cum_err += 1 - hit
        risks.append(cum_err / i)
    aurc = sum(risks) / n
    curve = []
    for cov in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0):
        k = max(1, int(round(cov * n)))
        hits_k = sum(hit for _, hit in ordered[:k])
        sel_acc = hits_k / k
        curve.append({
            "coverage": cov,
            "count": k,
            "selective_top1": round(sel_acc, 4),
            "selective_risk": round(1.0 - sel_acc, 4),
        })
    return round(aurc, 4), curve


def _compute_calibration(conf_hits: list[tuple[float, int]], n_bins: int = 10) -> dict[str, Any]:
    if not conf_hits:
        return {"brier_score": None, "ece": None, "reliability_bins": []}
    n = len(conf_hits)
    brier = sum((p - y) ** 2 for p, y in conf_hits) / n
    bins: list[list[tuple[float, int]]] = [[] for _ in range(n_bins)]
    for p, y in conf_hits:
        idx = min(n_bins - 1, max(0, int(p * n_bins)))
        bins[idx].append((p, y))
    ece = 0.0
    rel_bins = []
    for b_idx, items in enumerate(bins):
        lo = round(b_idx / n_bins, 2)
        hi = round((b_idx + 1) / n_bins, 2)
        if not items:
            rel_bins.append({"bin": [lo, hi], "count": 0, "mean_pred": None, "empirical_acc": None})
            continue
        mp = sum(p for p, _ in items) / len(items)
        acc = sum(y for _, y in items) / len(items)
        ece += (len(items) / n) * abs(mp - acc)
        rel_bins.append({
            "bin": [lo, hi],
            "count": len(items),
            "mean_pred": round(mp, 4),
            "empirical_acc": round(acc, 4),
        })
    return {
        "brier_score": round(brier, 4),
        "ece": round(ece, 4),
        "reliability_bins": rel_bins,
    }


def _summarize(
    records: list[dict[str, Any]],
    *,
    incumbent_hits: dict[str, int] | None = None,
    elapsed_s: float = 0.0,
    peak_mem_mib: float = 0.0,
) -> dict[str, Any]:
    n = max(1, len(records))
    t1 = sum(1 for r in records if r["rank"] == 1)
    t3 = sum(1 for r in records if r["rank"] is not None and r["rank"] <= 3)
    t5 = sum(1 for r in records if r["rank"] is not None and r["rank"] <= 5)
    mrr = sum(1.0 / r["rank"] for r in records if r["rank"] is not None) / n
    conf_hits = [(float(r["confidence"]), int(r["rank"] == 1)) for r in records]
    aurc, rc_curve = _compute_aurc(conf_hits)
    cal = _compute_calibration(conf_hits)
    covered = [r for r in records if not r["abstain"]]
    sel_t1 = sum(1 for r in covered if r["rank"] == 1) / max(1, len(covered))

    by_ds: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_fault: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_ds[r["dataset"]].append(r)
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
        }

    ds_agg = {k: _agg(v) for k, v in sorted(by_ds.items())}
    fault_agg = {k: _agg(v) for k, v in sorted(by_fault.items())}
    worst_ds = min(ds_agg.items(), key=lambda kv: kv[1]["top1"]) if ds_agg else None
    worst_fault = min(fault_agg.items(), key=lambda kv: kv[1]["top1"]) if fault_agg else None

    improvements = 0
    regressions = 0
    if incumbent_hits is not None:
        for r in records:
            hit = int(r["rank"] == 1)
            inc = incumbent_hits.get(r["anon_id"], 0)
            if hit == 1 and inc == 0:
                improvements += 1
            elif hit == 0 and inc == 1:
                regressions += 1

    return {
        "cases": len(records),
        "top1_hits": t1,
        "top1": round(t1 / n, 4),
        "top3": round(t3 / n, 4),
        "top5": round(t5 / n, 4),
        "mrr": round(mrr, 4),
        "aurc": aurc,
        "brier_score": cal["brier_score"],
        "ece": cal["ece"],
        "coverage": round(len(covered) / n, 4),
        "selective_top1_when_covered": round(sel_t1, 4),
        "risk_coverage_curve": rc_curve,
        "worst_application": {"name": worst_ds[0], **worst_ds[1]} if worst_ds else None,
        "worst_fault_family": {"name": worst_fault[0], **worst_fault[1]} if worst_fault else None,
        "by_dataset": ds_agg,
        "by_fault": fault_agg,
        "improvements_over_incumbent": improvements,
        "regressions_against_incumbent": regressions,
        "runtime_s": round(elapsed_s, 3),
        "peak_memory_mib": round(peak_mem_mib, 2),
    }


def _run_config(
    items: list[dict[str, Any]],
    *,
    mode: str,
    cfg: CausalEngineConfig | None = None,
    drop_fraction: float = 0.0,
) -> tuple[list[dict[str, Any]], float, float]:
    tracemalloc.start()
    sample_peak = 0
    t0 = time.perf_counter()
    recs: list[dict[str, Any]] = []
    for idx_case, it in enumerate(items):
        if idx_case == 5 and tracemalloc.is_tracing():
            _, sample_peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
        series = it["series"]
        if drop_fraction > 0.0:
            series = {
                col: vals
                for idx, (col, vals) in enumerate(series.items())
                if ((idx * 7 + len(col)) % 10) >= int(round(drop_fraction * 10))
            }
        if mode == "multimodal_v1":
            res = rank_multimodal_case(
                candidates=it["candidates"],
                series_by_column=series,
                log_summary=it["log_summary"],
                trace_summary=it["trace_summary"],
                use_logs_and_traces=True,
                use_topology=True,
                precomputed_metrics=None if drop_fraction > 0.0 else it["precomputed_metrics"],
            )
            ranked = res["ranking"]
            conf = float(res["confidence"])
            raw_conf = conf
            abstain = bool(res["abstain"])
        elif mode == "causal":
            res = rank_causal_case(
                candidates=it["candidates"],
                series_by_column=series,
                log_summary=it["log_summary"],
                trace_summary=it["trace_summary"],
                log_v2=it["log_v2"],
                trace_v2=it["trace_v2"],
                config=cfg,
                precomputed_metrics=None if drop_fraction > 0.0 else it["precomputed_metrics"],
            )
            ranked = res["ranking"]
            conf = float(res["confidence"])
            raw_conf = float(res["raw_confidence"])
            abstain = bool(res["abstain"])
        else:
            edges = (it["trace_v2"] or it["trace_summary"] or {}).get("edges") or []
            if mode == "baro":
                ranked = baro_repro(it["candidates"], series)
            elif mode == "microrca":
                ranked = microrca_repro(it["candidates"], series, edges)
            elif mode == "circa":
                ranked = circa_repro(it["candidates"], series, edges)
            elif mode == "microrank":
                ranked = microrank_repro(it["candidates"], it["trace_v2"] or it["trace_summary"])
            elif mode == "torai":
                ranked = torai_repro(it["candidates"], series, it["log_v2"], it["trace_v2"])
            else:
                raise ValueError(mode)
            conf = 0.5
            raw_conf = 0.5
            abstain = False

        root = it["root"]
        rk = ranked.index(root) + 1 if root in ranked else None
        recs.append({
            "anon_id": it["anon_id"],
            "case_id": it["case_id"],
            "dataset": it["dataset"],
            "fault": it["fault"],
            "root": root,
            "predicted": ranked[0] if ranked else None,
            "rank": rk,
            "confidence": conf,
            "raw_confidence": raw_conf,
            "abstain": abstain,
        })
    elapsed = time.perf_counter() - t0
    if tracemalloc.is_tracing():
        _, sample_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return recs, elapsed, sample_peak / (1024 * 1024)


def main() -> None:
    sha = _git_sha()
    print(f"Loading RCAEval splits (commit {sha[:7]})...")
    dev_items = _load_split_data("dev")
    val_items = _load_split_data("val")
    held_items = _load_split_data("heldout")
    re3tt_items = [x for x in held_items if x["dataset"] == "RE3-TT"]
    all_items = {"dev": dev_items, "val": val_items, "historical_heldout": held_items, "re3_tt_exposed": re3tt_items}

    # Define Experiments A-H first, then fit Platt & Isotonic calibrators STRICTLY on dev + val for I & J!
    ablation_specs: list[tuple[str, str, str, CausalEngineConfig | None]] = [
        ("A_metrics_only_incumbent", "Existing metrics-only incumbent", "causal", CausalEngineConfig(use_logs_and_traces=False, use_topology=False, enable_v2_features=False, enable_calibrated_selection=False)),
        ("B_multimodal_v1_baseline", "Existing multimodal v1 candidate", "multimodal_v1", None),
        ("C_v2_raw_features_only", "Enriched raw telemetry v2 without specificity/request/graph/adaptive upgrades", "causal", CausalEngineConfig(enable_v2_features=True, enable_service_local_specificity=False, enable_request_level_causal=False, enable_multihop_graph=False, enable_graph_independent=False, enable_adaptive_fusion=False, enable_calibrated_selection=False)),
        ("D_plus_service_local_specificity", "+ Service-local template IDF & starvation-drop IDF (fixes global 0-suppression)", "causal", CausalEngineConfig(enable_v2_features=True, enable_service_local_specificity=True, enable_request_level_causal=False, enable_multihop_graph=False, enable_graph_independent=False, enable_adaptive_fusion=False, enable_calibrated_selection=False)),
        ("E_plus_request_level_otel", "+ Request-level OTel leaf errors, self-time & per-operation novelty", "causal", CausalEngineConfig(enable_v2_features=True, enable_service_local_specificity=True, enable_request_level_causal=True, enable_multihop_graph=False, enable_graph_independent=False, enable_adaptive_fusion=False, enable_calibrated_selection=False)),
        ("F_plus_multihop_scc_graph", "+ Multi-hop Tarjan SCC DAG & common-callee triangulation", "causal", CausalEngineConfig(enable_v2_features=True, enable_service_local_specificity=True, enable_request_level_causal=True, enable_multihop_graph=True, enable_graph_independent=False, enable_adaptive_fusion=False, enable_calibrated_selection=False)),
        ("G_graph_independent_torai", "Graph-independent TORAI-style severity clustering (no call-graph edges)", "causal", CausalEngineConfig(enable_v2_features=True, enable_service_local_specificity=True, enable_request_level_causal=True, enable_multihop_graph=False, enable_graph_independent=True, enable_adaptive_fusion=True, use_topology=False, enable_calibrated_selection=False)),
        ("H_plus_adaptive_fusion", "+ Adaptive reliability-weighted fusion & negative-transfer guard", "causal", CausalEngineConfig(enable_v2_features=True, enable_service_local_specificity=True, enable_request_level_causal=True, enable_multihop_graph=True, enable_graph_independent=True, enable_adaptive_fusion=True, enable_calibrated_selection=False)),
    ]

    # Run incumbent first to build incumbent_hits map per split
    inc_hits: dict[str, dict[str, int]] = {}
    inc_recs_by_split: dict[str, list[dict[str, Any]]] = {}
    experiments_out: dict[str, Any] = {}
    h_dev_val_recs: list[dict[str, Any]] = []
    h_held_recs: list[dict[str, Any]] = []

    for exp_id, desc, mode, cfg in ablation_specs:
        exp_entry: dict[str, Any] = {"experiment_id": exp_id, "description": desc, "commit": sha, "splits": {}}
        for sp_name, items in all_items.items():
            recs, el, mem = _run_config(items, mode=mode, cfg=cfg)
            if exp_id == "A_metrics_only_incumbent":
                inc_hits[sp_name] = {r["anon_id"]: int(r["rank"] == 1) for r in recs}
                inc_recs_by_split[sp_name] = recs
            if exp_id == "H_plus_adaptive_fusion":
                if sp_name in ("dev", "val"):
                    h_dev_val_recs.extend(recs)
                elif sp_name == "historical_heldout":
                    h_held_recs = recs
            summ = _summarize(recs, incumbent_hits=inc_hits.get(sp_name), elapsed_s=el, peak_mem_mib=mem)
            exp_entry["splits"][sp_name] = summ
        experiments_out[exp_id] = exp_entry
        h_s = exp_entry["splits"]["historical_heldout"]
        r3_s = exp_entry["splits"]["re3_tt_exposed"]
        dv_s = exp_entry["splits"]["dev"]
        vl_s = exp_entry["splits"]["val"]
        print(
            f"{exp_id:34s} | DEV={dv_s['top1']:.4f} VAL={vl_s['top1']:.4f} | "
            f"HIST370={h_s['top1']:.4f} (+{h_s['improvements_over_incumbent']}/-{h_s['regressions_against_incumbent']}) | "
            f"RE3-TT={r3_s['top1_hits']:2d}/30 ({r3_s['top1']:.4f}, T3={r3_s['top3']:.4f}) | AURC={h_s['aurc']:.4f}"
        )

    # Fit Platt (logistic) and Isotonic calibrators STRICTLY on dev + val (n=365)!
    x_dv = np.array([[r["raw_confidence"]] for r in h_dev_val_recs], dtype=float)
    y_dv = np.array([int(r["rank"] == 1) for r in h_dev_val_recs], dtype=int)
    platt = LogisticRegression(C=2.0, solver="lbfgs")
    platt.fit(x_dv, y_dv)
    cal_slope = float(platt.coef_[0][0])
    cal_intercept = float(platt.intercept_[0])
    iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
    iso.fit(x_dv[:, 0], y_dv)

    # Experiments I & J: Calibrated Combined Causal Engine
    cfg_j = CausalEngineConfig(
        enable_v2_features=True,
        enable_service_local_specificity=True,
        enable_request_level_causal=True,
        enable_multihop_graph=True,
        enable_graph_independent=True,
        enable_adaptive_fusion=True,
        enable_calibrated_selection=True,
        cal_slope=round(cal_slope, 6),
        cal_intercept=round(cal_intercept, 6),
    )
    j_entry: dict[str, Any] = {
        "experiment_id": "J_combined_calibrated_causal_v2",
        "description": "Combined causal v2 engine with dev+val-fitted Platt probability calibration",
        "commit": sha,
        "platt_calibration_fitted_on_dev_val_only": {"slope": round(cal_slope, 6), "intercept": round(cal_intercept, 6), "fit_n": len(y_dv)},
        "splits": {},
    }
    j_held_recs: list[dict[str, Any]] = []
    for sp_name, items in all_items.items():
        recs, el, mem = _run_config(items, mode="causal", cfg=cfg_j)
        if sp_name == "historical_heldout":
            j_held_recs = recs
        j_entry["splits"][sp_name] = _summarize(recs, incumbent_hits=inc_hits[sp_name], elapsed_s=el, peak_mem_mib=mem)
    experiments_out["I_J_combined_calibrated_causal_v2"] = j_entry
    h_j = j_entry["splits"]["historical_heldout"]
    r3_j = j_entry["splits"]["re3_tt_exposed"]
    print(
        f"{'I_J_combined_calibrated_causal_v2':34s} | DEV={j_entry['splits']['dev']['top1']:.4f} VAL={j_entry['splits']['val']['top1']:.4f} | "
        f"HIST370={h_j['top1']:.4f} (+{h_j['improvements_over_incumbent']}/-{h_j['regressions_against_incumbent']}) | "
        f"RE3-TT={r3_j['top1_hits']:2d}/30 ({r3_j['top1']:.4f}, T3={r3_j['top3']:.4f}) | "
        f"Brier={h_j['brier_score']:.4f} ECE={h_j['ece']:.4f} AURC={h_j['aurc']:.4f}"
    )

    # Missing-telemetry (30% dropped) check on historical_heldout
    drop30_recs, drop30_el, drop30_mem = _run_config(held_items, mode="causal", cfg=cfg_j, drop_fraction=0.30)
    drop30_summary = _summarize(drop30_recs, incumbent_hits=inc_hits["historical_heldout"], elapsed_s=drop30_el, peak_mem_mib=drop30_mem)
    print(f"MISSING_30PCT_TELEMETRY (HIST370): Top1={drop30_summary['top1']:.4f}, Top3={drop30_summary['top3']:.4f}, Brier={drop30_summary['brier_score']:.4f}, ECE={drop30_summary['ece']:.4f}")

    # Research baselines comparison (BARO, MicroRCA, CIRCA, MicroRank, TORAI)
    print("\nRunning local research baseline reproductions...")
    baselines_out: dict[str, Any] = {
        "schema_version": "titan-omega-ix-research-baseline-comparison/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "commit": sha,
        "disclosure": "All baselines are faithful local reproductions executed on identical OpsBlaze RCAEval v1/v2 inputs; published paper numbers are NOT claimed as locally reproduced measurements.",
        "algorithms": {},
    }
    for b_name in ("baro", "microrca", "circa", "microrank", "torai"):
        b_splits = {}
        for sp_name, items in all_items.items():
            recs, el, mem = _run_config(items, mode=b_name)
            b_splits[sp_name] = _summarize(recs, incumbent_hits=inc_hits[sp_name], elapsed_s=el, peak_mem_mib=mem)
        baselines_out["algorithms"][f"{b_name}_repro"] = b_splits
        print(
            f"  {b_name+'_repro':18s} | DEV={b_splits['dev']['top1']:.4f} VAL={b_splits['val']['top1']:.4f} | "
            f"HIST370={b_splits['historical_heldout']['top1']:.4f} | RE3-TT={b_splits['re3_tt_exposed']['top1_hits']:2d}/30 ({b_splits['re3_tt_exposed']['top1']:.4f})"
        )
    baselines_out["algorithms"]["opsblaze_metrics_only_incumbent"] = experiments_out["A_metrics_only_incumbent"]["splits"]
    baselines_out["algorithms"]["opsblaze_multimodal_v1"] = experiments_out["B_multimodal_v1_baseline"]["splits"]
    baselines_out["algorithms"]["opsblaze_causal_v2_combined"] = j_entry["splits"]

    # Negative-transfer report across ALL 735 cases (dev + val + historical_heldout)
    all_inc_recs = inc_recs_by_split["dev"] + inc_recs_by_split["val"] + inc_recs_by_split["historical_heldout"]
    j_dev_recs, _, _ = _run_config(dev_items, mode="causal", cfg=cfg_j)
    j_val_recs, _, _ = _run_config(val_items, mode="causal", cfg=cfg_j)
    all_j_recs = j_dev_recs + j_val_recs + j_held_recs

    inc_by_id = {r["anon_id"]: r for r in all_inc_recs}
    nt_by_fault: dict[str, dict[str, int]] = defaultdict(lambda: {"cases": 0, "inc_t1": 0, "cand_t1": 0, "improvements": 0, "regressions": 0})
    regressed_cases: list[dict[str, Any]] = []
    improved_cases: list[dict[str, Any]] = []
    for r in all_j_recs:
        inc_r = inc_by_id[r["anon_id"]]
        f = r["fault"]
        ih = int(inc_r["rank"] == 1)
        ch = int(r["rank"] == 1)
        nt_by_fault[f]["cases"] += 1
        nt_by_fault[f]["inc_t1"] += ih
        nt_by_fault[f]["cand_t1"] += ch
        if ch == 1 and ih == 0:
            nt_by_fault[f]["improvements"] += 1
            improved_cases.append({"case_id": r["case_id"], "dataset": r["dataset"], "fault": f, "root": r["root"], "inc_rank": inc_r["rank"], "cand_rank": r["rank"]})
        elif ch == 0 and ih == 1:
            nt_by_fault[f]["regressions"] += 1
            regressed_cases.append({"case_id": r["case_id"], "dataset": r["dataset"], "fault": f, "root": r["root"], "inc_rank": inc_r["rank"], "cand_rank": r["rank"], "cand_predicted": r["predicted"]})

    # Calibration report (raw vs Platt vs Isotonic on historical_heldout & 30%-missing)
    raw_pairs = [(float(r["raw_confidence"]), int(r["rank"] == 1)) for r in h_held_recs]
    platt_pairs = [(float(r["confidence"]), int(r["rank"] == 1)) for r in j_held_recs]
    iso_preds = iso.predict(np.array([r["raw_confidence"] for r in h_held_recs], dtype=float))
    iso_pairs = [(float(p), int(r["rank"] == 1)) for p, r in zip(iso_preds, h_held_recs, strict=True)]
    drop30_pairs = [(float(r["confidence"]), int(r["rank"] == 1)) for r in drop30_recs]

    cal_report = {
        "schema_version": "titan-omega-ix-calibration-report/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "commit": sha,
        "calibrator_fit_partition": "dev + val ONLY (n=365; zero heldout labels used for fitting)",
        "platt_parameters": {"slope": round(cal_slope, 6), "intercept": round(cal_intercept, 6)},
        "historical_heldout_370": {
            "raw_uncalibrated": {"aurc": _compute_aurc(raw_pairs)[0], "risk_coverage_curve": _compute_aurc(raw_pairs)[1], **_compute_calibration(raw_pairs)},
            "platt_calibrated": {"aurc": _compute_aurc(platt_pairs)[0], "risk_coverage_curve": _compute_aurc(platt_pairs)[1], **_compute_calibration(platt_pairs)},
            "isotonic_calibrated": {"aurc": _compute_aurc(iso_pairs)[0], "risk_coverage_curve": _compute_aurc(iso_pairs)[1], **_compute_calibration(iso_pairs)},
        },
        "missing_30pct_telemetry_370": {
            "platt_calibrated": {"aurc": _compute_aurc(drop30_pairs)[0], "risk_coverage_curve": _compute_aurc(drop30_pairs)[1], **_compute_calibration(drop30_pairs)},
            "full_denominator_top1": drop30_summary["top1"],
            "full_denominator_top3": drop30_summary["top3"],
            "coverage": drop30_summary["coverage"],
            "selective_top1_when_covered": drop30_summary["selective_top1_when_covered"],
        },
    }

    # Write all 5 JSON deliverables
    (ENG_DIR / "TITAN_OMEGA_IX_RESEARCH_BASELINE_COMPARISON.json").write_text(json.dumps(baselines_out, indent=2) + "\n", encoding="utf-8")
    (ENG_DIR / "TITAN_OMEGA_IX_CAUSAL_ENGINE_EXPERIMENTS.json").write_text(
        json.dumps({
            "schema_version": "titan-omega-ix-causal-engine-experiments/v1",
            "generated_at": datetime.now(UTC).isoformat(),
            "commit": sha,
            "contamination_disclosure": "REPEATEDLY_CONSULTED_HISTORICAL_BENCHMARK_NOT_UNSEEN_HOLDOUT",
            "experiments": experiments_out,
            "incomplete_30pct_telemetry_heldout": drop30_summary,
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    (ENG_DIR / "TITAN_OMEGA_IX_ABLATION_STUDY.json").write_text(
        json.dumps({
            "schema_version": "titan-omega-ix-ablation-study/v1",
            "generated_at": datetime.now(UTC).isoformat(),
            "commit": sha,
            "ablation_table": [
                {
                    "experiment_id": k,
                    "description": v["description"],
                    "dev_top1": v["splits"]["dev"]["top1"],
                    "val_top1": v["splits"]["val"]["top1"],
                    "hist370_top1": v["splits"]["historical_heldout"]["top1"],
                    "hist370_top3": v["splits"]["historical_heldout"]["top3"],
                    "hist370_mrr": v["splits"]["historical_heldout"]["mrr"],
                    "hist370_aurc": v["splits"]["historical_heldout"]["aurc"],
                    "re3_tt_top1_hits": v["splits"]["re3_tt_exposed"]["top1_hits"],
                    "re3_tt_top1": v["splits"]["re3_tt_exposed"]["top1"],
                    "re3_tt_top3": v["splits"]["re3_tt_exposed"]["top3"],
                    "hist370_improvements": v["splits"]["historical_heldout"]["improvements_over_incumbent"],
                    "hist370_regressions": v["splits"]["historical_heldout"]["regressions_against_incumbent"],
                    "runtime_s": v["splits"]["historical_heldout"]["runtime_s"],
                    "peak_memory_mib": v["splits"]["historical_heldout"]["peak_memory_mib"],
                }
                for k, v in experiments_out.items()
            ],
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    (ENG_DIR / "TITAN_OMEGA_IX_NEGATIVE_TRANSFER_REPORT.json").write_text(
        json.dumps({
            "schema_version": "titan-omega-ix-negative-transfer-report/v1",
            "generated_at": datetime.now(UTC).isoformat(),
            "commit": sha,
            "total_cases_audited": len(all_j_recs),
            "total_incumbent_top1": sum(int(r["rank"] == 1) for r in all_inc_recs),
            "total_candidate_top1": sum(int(r["rank"] == 1) for r in all_j_recs),
            "total_improvements": len(improved_cases),
            "total_regressions": len(regressed_cases),
            "by_fault_family": dict(sorted(nt_by_fault.items())),
            "regressed_cases": regressed_cases,
            "improved_cases_count": len(improved_cases),
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    (ENG_DIR / "TITAN_OMEGA_IX_CALIBRATION_REPORT.json").write_text(json.dumps(cal_report, indent=2) + "\n", encoding="utf-8")
    print(f"\nALL 735-CASE NEGATIVE TRANSFER: inc={sum(int(r['rank']==1) for r in all_inc_recs)}/735 -> cand={sum(int(r['rank']==1) for r in all_j_recs)}/735 (+{len(improved_cases)} / -{len(regressed_cases)} regressions)")
    print("Regressed cases:", regressed_cases[:15])


if __name__ == "__main__":
    main()
