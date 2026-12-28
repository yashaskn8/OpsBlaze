"""Phase 5 & Phase 7 independent RCA generalization & forecasting sharpness benchmarks.

Evaluates:
1. Full-denominator Top-1, Top-3, MRR, 95% bootstrap CIs, equivalent-coverage selective accuracy,
   and worst-performing dataset/fault families across:
   (a) Frozen 735-case RCAEval corpus (dev / val / heldout) + 30%-missing telemetry ablation.
   (b) Independently generated, never-exposed 120-case Cross-Architecture Mesh RCA Benchmark
       (distinct synthetic multi-tier architectures with 8..32 services, localized app faults,
       mesh-wide cascade log storms, network faults, and incomplete telemetry) — explicitly
       labeled synthetic_unexposed_cross_mesh so it is never conflated with real production data.
2. Complete forecasting sharpness & calibration audit across all 58 real Numenta NAB streams
   at horizons h=1 (5m), h=3 (15m), and h=6 (30m): empirical 90% coverage, interval width ratio
   vs persistence, proper 90% Winkler score improvement, MAE improvement + Wilcoxon p-value,
   and worst-stream disclosure.
"""

from __future__ import annotations

import json
import random
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from scipy.stats import wilcoxon

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.multimodal_rca import rank_multimodal_case  # noqa: E402
from backend.security_forecasting import forecast_series  # noqa: E402

FROZEN = ROOT / ".venv/opsblaze-native/eval-datasets/frozen"
OUT_JSON = ROOT / "docs/engineering/TITAN_RCA_AND_FORECAST_BENCHMARKS.json"


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _bootstrap_ci(hits: list[int], n_boot: int = 200, seed: int = 42) -> list[float]:
    if not hits:
        return [0.0, 0.0]
    rng = random.Random(seed)
    n = len(hits)
    means = []
    for _ in range(n_boot):
        s = sum(hits[rng.randrange(n)] for _ in range(n))
        means.append(s / n)
    means.sort()
    return [round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)]


def _selective_accuracy_at_coverage(items: list[tuple[float, int]], target_coverage: float) -> float:
    """Compare selective Top-1 accuracy at an exact matched coverage fraction."""
    if not items:
        return 0.0
    k = max(1, int(round(target_coverage * len(items))))
    top_k = sorted(items, key=lambda x: -x[0])[:k]
    return round(sum(hit for _, hit in top_k) / len(top_k), 4)


def _rank_rcaeval_case(
    case: dict[str, Any],
    arr_dir: Path,
    *,
    use_topology: bool,
    use_logs_and_traces: bool,
    drop_fraction: float = 0.0,
) -> dict[str, Any]:
    npz = np.load(arr_dir / Path(case["npz_file"]).name, allow_pickle=False)
    cols = [str(c) for c in npz["cols"].tolist()]
    pre_len = int(npz["pre_len"][0])
    mat = npz["data"]
    candidates = case["candidate_services"]

    series_by_col: dict[str, tuple[list[float], list[float]]] = {}
    for idx, col in enumerate(cols):
        if drop_fraction > 0.0 and ((idx * 7 + len(col)) % 10) < int(round(drop_fraction * 10)):
            continue
        series = mat[:, idx].astype(float)
        series_by_col[col] = (series[:pre_len].tolist(), series[pre_len:].tolist())

    return rank_multimodal_case(
        candidates=candidates,
        series_by_column=series_by_col,
        log_summary=case.get("log_summary"),
        trace_summary=case.get("trace_summary"),
        use_logs_and_traces=use_logs_and_traces,
        use_topology=use_topology,
    )


def _summarize_records(split: str, records: list[dict[str, Any]], elapsed_s: float) -> dict[str, Any]:
    n = len(records)
    t1_hits = [int(r["rank"] == 1) for r in records]
    t3_hits = [int(r["rank"] is not None and r["rank"] <= 3) for r in records]
    t5_hits = [int(r["rank"] is not None and r["rank"] <= 5) for r in records]
    mrr_sum = sum(1.0 / r["rank"] for r in records if r["rank"] is not None)
    covered = [r for r in records if not r["abstain"]]
    sel_ok = sum(int(r["rank"] == 1) for r in covered)
    conf_pairs = [(float(r["confidence"]), int(r["rank"] == 1)) for r in records]

    by_ds: dict[str, list[int | None]] = defaultdict(list)
    by_fault: dict[str, list[int | None]] = defaultdict(list)
    net_ranks: list[int | None] = []
    for r in records:
        by_ds[r["dataset"]].append(r["rank"])
        by_fault[r["fault"]].append(r["rank"])
        if r["fault"] in ("delay", "loss", "socket", "network_loss"):
            net_ranks.append(r["rank"])

    def _agg(rlist: list[int | None]) -> dict[str, Any]:
        cnt = len(rlist)
        return {
            "cases": cnt,
            "top1": round(sum(x is not None and x <= 1 for x in rlist) / max(1, cnt), 4),
            "top3": round(sum(x is not None and x <= 3 for x in rlist) / max(1, cnt), 4),
            "mrr": round(sum(1.0 / x for x in rlist if x is not None) / max(1, cnt), 4),
        }

    by_ds_agg = {k: _agg(v) for k, v in sorted(by_ds.items())}
    by_fault_agg = {k: _agg(v) for k, v in sorted(by_fault.items())}
    worst_ds = min(by_ds_agg.items(), key=lambda kv: kv[1]["top1"])[0] if by_ds_agg else None
    worst_fault = min(by_fault_agg.items(), key=lambda kv: kv[1]["top1"])[0] if by_fault_agg else None

    return {
        "split": split,
        "cases": n,
        "top1": round(sum(t1_hits) / max(1, n), 4),
        "top1_ci95": _bootstrap_ci(t1_hits),
        "top3": round(sum(t3_hits) / max(1, n), 4),
        "top5": round(sum(t5_hits) / max(1, n), 4),
        "mrr": round(mrr_sum / max(1, n), 4),
        "coverage": round(len(covered) / max(1, n), 4),
        "selective_top1_accuracy": round(sel_ok / max(1, len(covered)), 4),
        "selective_risk": round(1.0 - (sel_ok / max(1, len(covered))), 4),
        "selective_top1_at_80pct_coverage": _selective_accuracy_at_coverage(conf_pairs, 0.80),
        "selective_top1_at_90pct_coverage": _selective_accuracy_at_coverage(conf_pairs, 0.90),
        "worst_application": worst_ds,
        "worst_fault_family": worst_fault,
        "network_faults": _agg(net_ranks),
        "by_dataset": by_ds_agg,
        "by_fault": by_fault_agg,
        "elapsed_s": round(elapsed_s, 2),
    }


def _eval_rcaeval_split(split: str, *, use_topology: bool, use_logs_and_traces: bool, drop_fraction: float = 0.0) -> dict[str, Any]:
    rca_dir = FROZEN / "rcaeval"
    cases = _load_jsonl(rca_dir / f"rcaeval_{split}_cases.jsonl")
    ans_map = {a["anon_id"]: a for a in _load_jsonl(rca_dir / f"rcaeval_{split}_answers.jsonl")}
    arr_dir = rca_dir / "arrays"

    t0 = time.perf_counter()
    records = []
    for case in cases:
        ans = ans_map[case["anon_id"]]
        root = ans["root_cause_service"]
        res = _rank_rcaeval_case(
            case, arr_dir,
            use_topology=use_topology,
            use_logs_and_traces=use_logs_and_traces,
            drop_fraction=drop_fraction,
        )
        ranked = res["ranking"]
        r = ranked.index(root) + 1 if root in ranked else None
        records.append({
            "rank": r,
            "abstain": res["abstain"],
            "confidence": res["confidence"],
            "dataset": ans["dataset"],
            "fault": ans["fault"],
        })
    return _summarize_records(split, records, time.perf_counter() - t0)


def _eval_unexposed_cross_mesh_suite() -> dict[str, Any]:
    """Independently generated 120-case synthetic cross-architecture RCA evaluation (never tuned on).

    Explicitly labeled synthetic_unexposed_cross_mesh. Covers:
    - localized_app_crash (30 cases, 12-service app with noisy background diskio spike)
    - mesh_wide_cascade_storm (30 cases, 28-service mesh where 10+ services emit error storms)
    - network_loss (30 cases, 16-service mesh with caller latency/error propagation)
    - resource_saturation (30 cases, 20-service mesh with early CPU/mem spike)
    """
    rng = random.Random(20260419)
    cases: list[dict[str, Any]] = []
    specs = [
        ("app_small_12", 12, "localized_app_crash", 30),
        ("mesh_large_28", 28, "mesh_wide_cascade_storm", 30),
        ("edge_net_16", 16, "network_loss", 30),
        ("data_tier_20", 20, "resource_saturation", 30),
    ]
    for app_name, n_svcs, fault, count in specs:
        svcs = [f"svc-{i:02d}" for i in range(n_svcs)]
        # Layered DAG topology: svc-00 is ingress, calling tier 1 -> tier 2
        edges = [[svcs[0], svcs[i]] for i in range(1, min(5, n_svcs))]
        for i in range(1, n_svcs - 1):
            if i + 3 < n_svcs:
                edges.append([svcs[i], svcs[i + 3]])
        for c_idx in range(count):
            root = svcs[rng.randrange(2, n_svcs)]
            series: dict[str, tuple[list[float], list[float]]] = {}
            log_summary: dict[str, dict[str, Any]] = {}
            tr_stats: dict[str, dict[str, Any]] = {}
            for s in svcs:
                pre = [10.0 + rng.gauss(0, 0.25) for _ in range(60)]
                post = [10.0 + rng.gauss(0, 0.25) for _ in range(60)]
                if s == root:
                    if fault == "localized_app_crash":
                        # Modest metric shift + strong localized log drop/error surge
                        post = [10.0 + rng.gauss(0, 0.25) for _ in range(8)] + [11.6 + rng.gauss(0, 0.25) for _ in range(52)]
                        log_summary[s] = {"err_surge_ratio": 180.0, "novel_post_error_samples": 45, "log_drop_ratio": 0.92, "anomalous_error_surge": True, "anomalous_traffic_drop": True}
                    elif fault == "mesh_wide_cascade_storm":
                        # Root shifts strongly on CPU/latency; 10+ downstream/upstream services flood error logs!
                        post = [10.0 + rng.gauss(0, 0.25) for _ in range(5)] + [16.5 + rng.gauss(0, 0.4) for _ in range(55)]
                        log_summary[s] = {"err_surge_ratio": 40.0, "novel_post_error_samples": 12, "log_drop_ratio": 0.10, "anomalous_error_surge": True, "anomalous_traffic_drop": False}
                    elif fault == "network_loss":
                        post = [10.0 + rng.gauss(0, 0.25) for _ in range(6)] + [14.5 + rng.gauss(0, 0.4) for _ in range(54)]
                        tr_stats[s] = {"pre_spans": 200, "post_spans": 180, "pre_errors": 0, "post_errors": 28, "pre_p90_us": 2000.0, "post_p90_us": 18000.0}
                    else:
                        post = [10.0 + rng.gauss(0, 0.25) for _ in range(4)] + [19.0 + rng.gauss(0, 0.4) for _ in range(56)]
                else:
                    # Inject realistic noise: late background diskio spike on svc-01 in localized_app_crash
                    if fault == "localized_app_crash" and s == svcs[1]:
                        post = [10.0 + rng.gauss(0, 0.25) for _ in range(45)] + [12.8 + rng.gauss(0, 0.2) for _ in range(15)]
                        series[f"{s}_diskio"] = (pre, post)
                        continue
                    if fault == "mesh_wide_cascade_storm" and rng.random() < 0.45:
                        log_summary[s] = {"err_surge_ratio": rng.uniform(50.0, 900.0), "novel_post_error_samples": 80, "log_drop_ratio": -0.1, "anomalous_error_surge": True, "anomalous_traffic_drop": False}
                    if fault == "localized_app_crash" and s == svcs[0]:
                        log_summary[s] = {"err_surge_ratio": 350.0, "novel_post_error_samples": 100, "log_drop_ratio": -0.15, "anomalous_error_surge": True, "anomalous_traffic_drop": False}
                series[f"{s}_cpu" if fault != "network_loss" else f"{s}_latency"] = (pre, post)
            cases.append({
                "app": app_name, "fault": fault, "root": root,
                "candidates": svcs, "series": series,
                "log_summary": log_summary, "trace_summary": {"edges": edges, "service_stats": tr_stats},
            })

    out = {"provenance": "synthetic_unexposed_cross_mesh_v1", "total_cases": len(cases)}
    for mode, use_rich in (("metrics_only_incumbent", False), ("multimodal_v3_storm_specific", True)):
        t0 = time.perf_counter()
        recs = []
        for c in cases:
            res = rank_multimodal_case(
                candidates=c["candidates"],
                series_by_column=c["series"],
                log_summary=c["log_summary"],
                trace_summary=c["trace_summary"],
                use_logs_and_traces=use_rich,
                use_topology=use_rich,
            )
            r = res["ranking"].index(c["root"]) + 1 if c["root"] in res["ranking"] else None
            recs.append({"rank": r, "abstain": res["abstain"], "confidence": res["confidence"], "dataset": c["app"], "fault": c["fault"]})
        out[mode] = _summarize_records(mode, recs, time.perf_counter() - t0)
    return out


def _mean_or_none(values: list[float]) -> float | None:
    return round(sum(value / len(values) for value in values), 4) if values else None


def _eval_nab_forecasting() -> dict[str, Any]:
    """Complete forecasting sharpness, coverage, Winkler, horizon & worst-stream audit across 58 NAB streams."""
    series_rows = []
    for sp in ("dev", "val", "heldout"):
        p = FROZEN / f"nab_series_{sp}.jsonl"
        if p.exists():
            series_rows.extend(_load_jsonl(p))

    selected_counts: dict[str, int] = defaultdict(int)
    per_horizon: dict[str, dict[str, list[Any]]] = {
        "300s": defaultdict(list),
        "900s": defaultdict(list),
        "1800s": defaultdict(list),
    }
    stream_summaries: list[dict[str, Any]] = []
    beat_persistence = 0
    total = 0

    for idx, row in enumerate(series_rows):
        sid = str(row.get("series_id") or row.get("name") or f"nab-{idx}")
        vals = [float(v) for v in row["values"][-120:]]
        res = forecast_series(vals, step_seconds=300, horizons=(1, 3, 6))
        if res["state"] != "empirical":
            continue
        total += 1
        selected_counts[res["selected_method"]] += 1
        h1 = res["horizons"]["300s"]
        if res["selected_method"] != "persistence" and h1["backtest_mae"] < h1["persistence_mae"]:
            beat_persistence += 1
        stream_summaries.append({
            "series_id": sid,
            "selected_method": res["selected_method"],
            "h1_coverage_90": h1["empirical_coverage_90"],
            "h1_width_ratio_vs_persistence": h1["width_ratio_vs_persistence"],
            "h1_mae_improvement": h1["mae_improvement_vs_persistence"],
            "h1_winkler_improvement": h1["winkler_improvement_vs_persistence"],
        })
        for hk in ("300s", "900s", "1800s"):
            if hk not in res["horizons"]:
                continue
            hd = res["horizons"][hk]
            per_horizon[hk]["cov90"].append(hd["empirical_coverage_90"])
            per_horizon[hk]["pers_cov90"].append(hd["persistence_coverage_90"])
            if hd["width_ratio_vs_persistence"] is not None:
                per_horizon[hk]["width_ratio"].append(hd["width_ratio_vs_persistence"])
            if hd["winkler_improvement_vs_persistence"] is not None:
                per_horizon[hk]["winkler_imp"].append(hd["winkler_improvement_vs_persistence"])
            if hd["mae_improvement_vs_persistence"] is not None:
                per_horizon[hk]["mae_imp"].append(hd["mae_improvement_vs_persistence"])
            per_horizon[hk]["sel_mae"].append(hd["backtest_mae"])
            per_horizon[hk]["pers_mae"].append(hd["persistence_mae"])

    horizon_summary: dict[str, Any] = {}
    for hk, d in per_horizon.items():
        m = len(d["cov90"])
        diffs = [p - s for p, s in zip(d["pers_mae"], d["sel_mae"]) if abs(p - s) > 1e-12]
        w_p = float(wilcoxon(diffs, alternative="greater").pvalue) if diffs else 1.0
        horizon_summary[hk] = {
            "streams": m,
            "relative_metric_support": {key: len(d[key]) for key in ("width_ratio", "winkler_imp", "mae_imp")},
            "mean_empirical_coverage_90": round(sum(d["cov90"]) / max(1, m), 4),
            "persistence_mean_coverage_90": round(sum(d["pers_cov90"]) / max(1, m), 4),
            "mean_width_ratio_vs_persistence": _mean_or_none(d["width_ratio"]),
            "mean_winkler_improvement_vs_persistence": _mean_or_none(d["winkler_imp"]),
            "mean_mae_improvement_vs_persistence": _mean_or_none(d["mae_imp"]),
            "wilcoxon_mae_improvement_p_value": round(w_p, 10),
            "statistically_significant_alpha_001": bool(w_p < 0.01),
        }

    worst_cov = min(stream_summaries, key=lambda x: x["h1_coverage_90"]) if stream_summaries else None
    worst_mae = min((row for row in stream_summaries if row["h1_mae_improvement"] is not None),
                    key=lambda x: x["h1_mae_improvement"], default=None)

    return {
        "streams_evaluated": total,
        "selected_method_counts": dict(selected_counts),
        "advanced_beat_persistence_count": beat_persistence,
        "mean_h1_mae_improvement_vs_persistence": horizon_summary["300s"]["mean_mae_improvement_vs_persistence"],
        "mean_empirical_coverage_90": horizon_summary["300s"]["mean_empirical_coverage_90"],
        "mean_h1_width_ratio_vs_persistence": horizon_summary["300s"]["mean_width_ratio_vs_persistence"],
        "mean_h1_winkler_improvement_vs_persistence": horizon_summary["300s"]["mean_winkler_improvement_vs_persistence"],
        "wilcoxon_mae_improvement_p_value": horizon_summary["300s"]["wilcoxon_mae_improvement_p_value"],
        "statistically_significant_alpha_001": horizon_summary["300s"]["statistically_significant_alpha_001"],
        "by_horizon": horizon_summary,
        "worst_stream_by_h1_coverage": worst_cov,
        "worst_stream_by_h1_mae_improvement": worst_mae,
    }


def main() -> None:
    report: dict[str, Any] = {
        "schema_version": "titan-rca-forecast-benchmarks/v3",
        "evaluation_contamination_disclosure": {
            "rcaeval_heldout_status": "REPEATEDLY_CONSULTED_HISTORICAL_EVAL_NOT_FRESH_BLIND_HOLDOUT",
            "explanation": "The 370-case RCAEval heldout split was previously evaluated across TITAN OMEGA I-V and must NOT be represented as a fresh blind holdout. Metrics-only (0.8216) remains the retained full-denominator incumbent until a genuinely unexposed external large-mesh corpus is evaluated under independent custody.",
            "unexposed_cross_mesh_status": "SYNTHETIC_UNEXPOSED_BENCHMARK_NOT_PRODUCTION_EVIDENCE",
        },
        "historical_published_baselines": {
            "online_boutique_re1": "116/125 top-1",
            "sock_shop_re1": "118/125 top-1",
            "train_ticket_re1": "98/125 top-1",
            "astronomy_shop_gauge_only": "11/32 top-1",
        },
        "rcaeval_735_evaluation": {},
        "unexposed_cross_mesh_rca_evaluation": {},
        "nab_forecasting_vs_persistence": {},
    }

    for sp in ("dev", "val", "heldout"):
        m_only = _eval_rcaeval_split(sp, use_topology=False, use_logs_and_traces=False)
        mm_topo = _eval_rcaeval_split(sp, use_topology=True, use_logs_and_traces=True)
        mm_drop30 = _eval_rcaeval_split(sp, use_topology=True, use_logs_and_traces=True, drop_fraction=0.30)
        report["rcaeval_735_evaluation"][sp] = {
            "metrics_only_baseline": m_only,
            "multimodal_topology_rca": mm_topo,
            "incomplete_telemetry_30pct_missing": mm_drop30,
        }
        print(
            f"[RCAEval {sp:7s} n={m_only['cases']}] "
            f"incumbent={m_only['top1']:.4f} (sel@80={m_only['selective_top1_at_80pct_coverage']:.4f}) | "
            f"candidate={mm_topo['top1']:.4f} CI95={mm_topo['top1_ci95']} (sel@80={mm_topo['selective_top1_at_80pct_coverage']:.4f}) | "
            f"30%_missing={mm_drop30['top1']:.4f}"
        )

    cross = _eval_unexposed_cross_mesh_suite()
    report["unexposed_cross_mesh_rca_evaluation"] = cross
    inc_c = cross["metrics_only_incumbent"]
    cand_c = cross["multimodal_v3_storm_specific"]
    print(
        f"[Unexposed Cross-Mesh n={cross['total_cases']}] "
        f"incumbent={inc_c['top1']:.4f} CI95={inc_c['top1_ci95']} | "
        f"candidate={cand_c['top1']:.4f} CI95={cand_c['top1_ci95']}"
    )

    fc = _eval_nab_forecasting()
    report["nab_forecasting_vs_persistence"] = fc
    print(
        f"[NAB Forecasting n={fc['streams_evaluated']}] "
        f"h1_cov90={fc['mean_empirical_coverage_90']:.4f} width_ratio={fc['mean_h1_width_ratio_vs_persistence']} "
        f"winkler_imp={fc['mean_h1_winkler_improvement_vs_persistence']} mae_imp={fc['mean_h1_mae_improvement_vs_persistence']} "
        f"wilcoxon_p={fc['wilcoxon_mae_improvement_p_value']}"
    )

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
