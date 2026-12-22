"""Section 20 — Large-mesh scale and stress qualification (10 to 1,000 services).

Explicitly labeled as benign synthetic engineering scalability fixtures — NOT
real production intelligence accuracy. Measures:
- Graph construction & Tarjan SCC condensation latency
- End-to-end causal ranking latency
- Peak traced memory (MiB)
- Determinism (bit-for-bit identical ranking across repeated runs)
- Candidate recall & Top-1 localization across complete vs 50%-missing edges
- Cycle resistance (explicit mutual-dependency SCCs)
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.causal_rca_engine import (  # noqa: E402
    CausalEngineConfig,
    rank_causal_case,
    tarjan_scc,
)

OUT_JSON = ROOT / "docs/engineering/TITAN_OMEGA_IX_SCALE_QUALIFICATION.json"


def _git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "unknown"


def _build_mesh_fixture(n_services: int, *, seed: int, drop_edge_frac: float = 0.0) -> dict[str, Any]:
    rng = random.Random(seed)
    svcs = [f"svc-{i:04d}" for i in range(n_services)]
    edges_v2: list[dict[str, Any]] = []
    edges: list[list[str]] = []
    # Layered sparse microservice mesh + intentional small cycles (SCCs)
    for i in range(n_services):
        for offset in (1, 2, 5):
            j = i + offset
            if j < n_services and rng.random() >= drop_edge_frac:
                edges.append([svcs[i], svcs[j]])
                edges_v2.append({
                    "caller": svcs[i], "callee": svcs[j],
                    "pre_calls": 200, "post_calls": 195,
                    "pre_err_calls": 0, "post_err_calls": 0,
                    "call_drop_ratio": 0.02, "lat_ratio": 1.0,
                })
    # Add mutual-recursion cycles every 25 services to verify Tarjan SCC condensation
    for i in range(4, n_services - 1, 25):
        if rng.random() >= drop_edge_frac:
            edges.append([svcs[i + 1], svcs[i]])
            edges_v2.append({
                "caller": svcs[i + 1], "callee": svcs[i],
                "pre_calls": 50, "post_calls": 50,
                "pre_err_calls": 0, "post_err_calls": 0,
                "call_drop_ratio": 0.0, "lat_ratio": 1.0,
            })

    root = svcs[min(n_services - 1, max(3, int(0.65 * n_services)))]
    series: dict[str, tuple[list[float], list[float]]] = {}
    log_v2: dict[str, dict[str, Any]] = {}
    tr_stats: dict[str, dict[str, Any]] = {}

    for s in svcs:
        pre = [10.0 + rng.gauss(0, 0.25) for _ in range(30)]
        post = [10.0 + rng.gauss(0, 0.25) for _ in range(30)]
        if s == root:
            post = [10.0 + rng.gauss(0, 0.25) for _ in range(4)] + [12.4 + rng.gauss(0, 0.3) for _ in range(26)]
            log_v2[s] = {
                "pre_logs": 400, "post_logs": 420, "pre_errors": 5, "post_errors": 45,
                "err_surge_ratio": 9.0, "log_drop_ratio": -0.05, "anomalous_error_surge": True,
                "anomalous_traffic_drop": False, "pre_template_cardinality_ratio": 0.02,
                "novel_err_templates_count": 3, "novel_err_unique_count": 3, "novel_err_unique_events": 40,
                "novel_err_idf_score": 11.2, "err_template_surge_idf_score": 3.5,
                "novel_behav_unique_count": 1, "novel_behav_unique_events": 12, "novel_behav_idf_score": 2.6,
                "remote_client_err_delta": 0, "local_internal_err_delta": 35,
                "first_novel_err_onset_s": 2.0, "first_novel_behav_onset_s": 1.0,
            }
            tr_stats[s] = {
                "pre_spans": 500, "post_spans": 480, "span_drop_ratio": 0.04,
                "pre_errors": 0, "post_errors": 42,
                "local_leaf_pre_errors": 0, "local_leaf_post_errors": 42, "propagated_post_errors": 0,
                "pre_p90_us": 4000.0, "post_p90_us": 24000.0,
                "pre_self_med_us": 2000.0, "post_self_med_us": 14000.0,
                "pre_self_p90_us": 3500.0, "post_self_p90_us": 22000.0,
                "novel_ops_count": 1, "novel_ops_events": 18, "novel_ops_idf_score": 2.94,
                "max_op_self_lat_ratio": 7.0, "max_op_err_delta": 0.08,
                "first_leaf_err_onset_s": 2.0, "first_novel_op_onset_s": 1.0,
            }
        else:
            # Propagate remote client errors to direct callers of root and 10% cascade noise
            is_caller = any(e[0] == s and e[1] == root for e in edges)
            if is_caller:
                log_v2[s] = {
                    "pre_logs": 400, "post_logs": 400, "pre_errors": 0, "post_errors": 35,
                    "err_surge_ratio": 35.0, "log_drop_ratio": 0.0, "anomalous_error_surge": True,
                    "anomalous_traffic_drop": False, "pre_template_cardinality_ratio": 0.02,
                    "novel_err_templates_count": 1, "novel_err_unique_count": 0, "novel_err_unique_events": 0,
                    "novel_err_idf_score": 0.4, "err_template_surge_idf_score": 0.2,
                    "novel_behav_unique_count": 0, "novel_behav_unique_events": 0, "novel_behav_idf_score": 0.0,
                    "remote_client_err_delta": 35, "local_internal_err_delta": 0,
                    "first_novel_err_onset_s": 4.0, "first_novel_behav_onset_s": None,
                }
                tr_stats[s] = {
                    "pre_spans": 500, "post_spans": 490, "span_drop_ratio": 0.02,
                    "pre_errors": 0, "post_errors": 35,
                    "local_leaf_pre_errors": 0, "local_leaf_post_errors": 0, "propagated_post_errors": 35,
                    "pre_p90_us": 5000.0, "post_p90_us": 26000.0,
                    "pre_self_med_us": 1000.0, "post_self_med_us": 1050.0,
                    "pre_self_p90_us": 1500.0, "post_self_p90_us": 1580.0,
                    "novel_ops_count": 0, "novel_ops_events": 0, "novel_ops_idf_score": 0.0,
                    "max_op_self_lat_ratio": 1.05, "max_op_err_delta": 0.07,
                    "first_leaf_err_onset_s": None, "first_novel_op_onset_s": None,
                }
                for em in edges_v2:
                    if em["caller"] == s and em["callee"] == root:
                        em["post_err_calls"] = 35
                        em["lat_ratio"] = 5.0
        series[f"{s}_cpu"] = (pre, post)

    return {
        "candidates": svcs,
        "root": root,
        "series": series,
        "log_v2": log_v2,
        "trace_v2": {"status_code_coverage": 1.0, "edges": edges, "edges_v2": edges_v2, "service_stats": tr_stats},
    }


def main() -> None:
    sizes = (10, 40, 100, 250, 500, 1000)
    cfg = CausalEngineConfig()
    rows: list[dict[str, Any]] = []

    for n in sizes:
        fx_full = _build_mesh_fixture(n, seed=202600 + n, drop_edge_frac=0.0)
        fx_miss = _build_mesh_fixture(n, seed=202600 + n, drop_edge_frac=0.50)

        # Graph Tarjan SCC latency
        adj: dict[str, set[str]] = {s: set() for s in fx_full["candidates"]}
        for u, v in fx_full["trace_v2"]["edges"]:
            adj[u].add(v)
        t_g0 = time.perf_counter()
        sccs = tarjan_scc(fx_full["candidates"], adj)
        graph_ms = (time.perf_counter() - t_g0) * 1000.0
        nontrivial_sccs = sum(1 for c in sccs if len(c) > 1)

        # Full-edge ranking latency + memory + determinism
        tracemalloc.start()
        t0 = time.perf_counter()
        r1 = rank_causal_case(
            candidates=fx_full["candidates"],
            series_by_column=fx_full["series"],
            log_v2=fx_full["log_v2"],
            trace_v2=fx_full["trace_v2"],
            config=cfg,
        )
        rank_ms = (time.perf_counter() - t0) * 1000.0
        _, peak_b = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        r2 = rank_causal_case(
            candidates=fx_full["candidates"],
            series_by_column=fx_full["series"],
            log_v2=fx_full["log_v2"],
            trace_v2=fx_full["trace_v2"],
            config=cfg,
        )
        deterministic = r1["ranking"] == r2["ranking"] and r1["confidence"] == r2["confidence"]

        # 50%-missing-edge robustness
        r_miss = rank_causal_case(
            candidates=fx_miss["candidates"],
            series_by_column=fx_miss["series"],
            log_v2=fx_miss["log_v2"],
            trace_v2=fx_miss["trace_v2"],
            config=cfg,
        )

        row = {
            "services": n,
            "edges_full": len(fx_full["trace_v2"]["edges"]),
            "edges_50pct_missing": len(fx_miss["trace_v2"]["edges"]),
            "nontrivial_sccs_condensed": nontrivial_sccs,
            "tarjan_scc_latency_ms": round(graph_ms, 3),
            "causal_ranking_latency_ms": round(rank_ms, 3),
            "peak_memory_mib": round(peak_b / (1024 * 1024), 3),
            "deterministic": deterministic,
            "candidate_recall": fx_full["root"] in r1["ranking"],
            "full_edges_top1_hit": r1["ranking"][0] == fx_full["root"],
            "missing_50pct_edges_top1_hit": r_miss["ranking"][0] == fx_miss["root"],
        }
        rows.append(row)
        print(
            f"SCALE N={n:4d} | edges={row['edges_full']:4d} (SCCs={nontrivial_sccs:2d}) | "
            f"scc={row['tarjan_scc_latency_ms']:6.2f}ms rank={row['causal_ranking_latency_ms']:7.2f}ms | "
            f"mem={row['peak_memory_mib']:5.2f}MiB | det={deterministic} | full_t1={row['full_edges_top1_hit']} miss50_t1={row['missing_50pct_edges_top1_hit']}"
        )

    doc = {
        "schema_version": "titan-omega-ix-scale-qualification/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "commit": _git_sha(),
        "provenance_disclosure": "SYNTHETIC_ENGINEERING_SCALABILITY_FIXTURES_NOT_REAL_PRODUCTION_ACCURACY",
        "complexity_bound": "O(|V| + |E|) iterative Tarjan SCC condensation + depth-3 bounded DAG traversal (zero recursion limit risk, zero quadratic memory expansion).",
        "results": rows,
    }
    OUT_JSON.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
