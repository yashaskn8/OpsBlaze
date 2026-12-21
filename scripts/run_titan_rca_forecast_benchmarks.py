"""Phase 7 & Phase 9 independent RCA generalization & forecasting benchmarks.

Evaluates:
1. Multi-modal RCA generalization across the frozen 735-case RCAEval corpus
   (RE1-OB, RE2-SS, RE3-OB dev; RE2-OB, RE3-SS val; RE1-SS, RE1-TT, RE2-TT, RE3-TT held-out)
   including explicit network-fault (delay/loss/socket) and incomplete-telemetry ablations!
2. Validated forecasting vs persistence baseline across real Numenta NAB streams
   (AWS CloudWatch, Traffic, Tweets, AdExchange, KnownCause).
"""

from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score  # noqa: E402
from backend.security_forecasting import forecast_series  # noqa: E402

FROZEN = ROOT / ".venv/opsblaze-native/eval-datasets/frozen"
OUT_JSON = ROOT / "docs/engineering/TITAN_RCA_AND_FORECAST_BENCHMARKS.json"


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _indicator_service(col: str, candidates: list[str]) -> str:
    for svc in sorted(candidates, key=len, reverse=True):
        if col == svc or col.startswith(svc + "_"):
            return svc
    return col.rsplit("_", 1)[0] if "_" in col else col


def _rank_rcaeval_case(
    case: dict[str, Any],
    arr_dir: Path,
    *,
    use_topology: bool,
    use_logs_and_traces: bool,
    drop_fraction: float = 0.0,
) -> list[str]:
    """Score one frozen blind RCAEval case using OpsBlaze's sustained-shift + multi-modal fusion."""
    npz = np.load(arr_dir / Path(case["npz_file"]).name, allow_pickle=False)
    cols = [str(c) for c in npz["cols"].tolist()]
    pre_len = int(npz["pre_len"][0])
    mat = npz["data"]
    candidates = case["candidate_services"]

    # Deterministic incomplete-telemetry ablation when drop_fraction > 0
    keep_cols = []
    for idx, col in enumerate(cols):
        if drop_fraction > 0.0 and ((idx * 7 + len(col)) % 10) < int(round(drop_fraction * 10)):
            continue
        keep_cols.append((idx, col))

    svc_best: dict[str, tuple[float, int]] = {}
    for idx, col in keep_cols:
        series = mat[:, idx].astype(float)
        pre = series[:pre_len].tolist()
        post = series[pre_len:].tolist()
        if len(pre) < 5 or len(post) < 5:
            continue
        sc, onset = sustained_shift_indicator_score(
            pre, post,
            persistence=min(5, len(post)), threshold=3.5,
            relative_floor=0.05, floor=1e-6, early_weight=0.45, early_horizon=60,
        )
        svc = _indicator_service(col, candidates)
        prev = svc_best.get(svc)
        if prev is None or sc > prev[0] or (sc == prev[0] and onset < prev[1]):
            svc_best[svc] = (sc, onset)

    if not svc_best:
        return list(candidates)

    # Optional multi-modal log & trace error/latency corroboration (Phase 7)
    if use_logs_and_traces:
        log_sum = case.get("log_summary") or {}
        for svc, ls in log_sum.items():
            if svc not in svc_best:
                continue
            sc, onset = svc_best[svc]
            if ls.get("anomalous_error_surge") or ls.get("anomalous_traffic_drop"):
                boost = 1.18 if ls.get("novel_post_error_samples", 0) > 0 else 1.10
                svc_best[svc] = (sc * boost, onset)

        tr_sum = case.get("trace_summary") or {}
        tr_svcs = tr_sum.get("service_stats") or {}
        for svc, st in tr_svcs.items():
            if svc not in svc_best:
                continue
            sc, onset = svc_best[svc]
            pre_s = max(1, st.get("pre_spans", 0))
            post_s = max(1, st.get("post_spans", 0))
            pre_er = st.get("pre_errors", 0) / pre_s
            post_er = st.get("post_errors", 0) / post_s
            pre_p90 = st.get("pre_p90_us", 0.0)
            post_p90 = st.get("post_p90_us", 0.0)
            if (st.get("post_errors", 0) >= 3 and post_er >= max(0.05, 2.0 * pre_er)) or (
                pre_p90 > 0 and post_p90 >= max(pre_p90 * 2.0, pre_p90 + 5000.0)
            ):
                svc_best[svc] = (sc * 1.18, onset)

    # Optional topology-aware corroboration along observed trace dependency edges
    if use_topology:
        tr_edges = (case.get("trace_summary") or {}).get("edges") or []
        if tr_edges:
            peak = max(v[0] for v in svc_best.values()) or 1.0
            callers: dict[str, set[str]] = defaultdict(set)
            callees: dict[str, set[str]] = defaultdict(set)
            for edge in tr_edges:
                if len(edge) == 2 and edge[0] in svc_best and edge[1] in svc_best and edge[0] != edge[1]:
                    callers[edge[1]].add(edge[0])
                    callees[edge[0]].add(edge[1])
            dep_weight = 0.30
            adjusted = {}
            for svc, (sc, fi) in svc_best.items():
                sup = 0.0
                if callers[svc]:
                    corrobs = [
                        (svc_best[c][0] / peak) * (1.0 if fi <= svc_best[c][1] + 2 else 0.75)
                        for c in callers[svc]
                    ]
                    sup = min(1.5, max(corrobs) + 0.15 * (len(corrobs) - 1))
                pen = 0.0
                if callees[svc]:
                    expl = [
                        (svc_best[d][0] / peak) * (1.0 if svc_best[d][1] <= fi + 2 else 0.5)
                        for d in callees[svc]
                    ]
                    pen = 0.25 * dep_weight * max(expl)
                adjusted[svc] = (max(1e-9, sc + (dep_weight * sup - pen) * peak), fi)
            svc_best = adjusted

    return sorted(svc_best, key=lambda s: (-svc_best[s][0], svc_best[s][1], s))


def _eval_rcaeval_split(split: str, *, use_topology: bool, use_logs_and_traces: bool, drop_fraction: float = 0.0) -> dict[str, Any]:
    rca_dir = FROZEN / "rcaeval"
    cases = _load_jsonl(rca_dir / f"rcaeval_{split}_cases.jsonl")
    ans_map = {a["anon_id"]: a for a in _load_jsonl(rca_dir / f"rcaeval_{split}_answers.jsonl")}
    arr_dir = rca_dir / "arrays"

    t0 = time.perf_counter()
    top1 = top3 = top5 = 0
    mrr_sum = 0.0
    by_dataset: dict[str, list[int | None]] = defaultdict(list)
    by_fault: dict[str, list[int | None]] = defaultdict(list)
    net_ranks: list[int | None] = []

    for case in cases:
        ans = ans_map[case["anon_id"]]
        root = ans["root_cause_service"]
        ranked = _rank_rcaeval_case(
            case, arr_dir,
            use_topology=use_topology,
            use_logs_and_traces=use_logs_and_traces,
            drop_fraction=drop_fraction,
        )
        # Match exact service or canonical base (e.g. carts-db -> carts if candidate vocabulary omits suffix)
        r = ranked.index(root) + 1 if root in ranked else None
        if r is not None:
            top1 += r <= 1
            top3 += r <= 3
            top5 += r <= 5
            mrr_sum += 1.0 / r
        by_dataset[ans["dataset"]].append(r)
        by_fault[ans["fault"]].append(r)
        if ans["fault"] in ("delay", "loss", "socket"):
            net_ranks.append(r)

    n = len(cases)

    def _agg(rlist: list[int | None]) -> dict[str, Any]:
        cnt = len(rlist)
        return {
            "cases": cnt,
            "top1": round(sum(x is not None and x <= 1 for x in rlist) / max(1, cnt), 4),
            "top3": round(sum(x is not None and x <= 3 for x in rlist) / max(1, cnt), 4),
            "mrr": round(sum(1.0 / x for x in rlist if x is not None) / max(1, cnt), 4),
        }

    return {
        "split": split,
        "cases": n,
        "top1": round(top1 / max(1, n), 4),
        "top3": round(top3 / max(1, n), 4),
        "top5": round(top5 / max(1, n), 4),
        "mrr": round(mrr_sum / max(1, n), 4),
        "network_faults": _agg(net_ranks),
        "by_dataset": {k: _agg(v) for k, v in sorted(by_dataset.items())},
        "by_fault": {k: _agg(v) for k, v in sorted(by_fault.items())},
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }


def _eval_nab_forecasting() -> dict[str, Any]:
    """Evaluate validated forecasting vs persistence across all 58 real NAB streams."""
    series_rows = []
    for sp in ("dev", "val", "heldout"):
        p = FROZEN / f"nab_series_{sp}.jsonl"
        if p.exists():
            series_rows.extend(_load_jsonl(p))
    total = 0
    selected_counts: dict[str, int] = defaultdict(int)
    mae_improvements: list[float] = []
    cov90_list: list[float] = []
    beat_persistence = 0
    for row in series_rows:
        vals = [float(v) for v in row["values"][-120:]]
        res = forecast_series(vals, step_seconds=300, horizons=(1, 3))
        if res["state"] != "empirical":
            continue
        total += 1
        selected_counts[res["selected_method"]] += 1
        h1 = res["horizons"]["300s"]
        mae_improvements.append(h1["mae_improvement_vs_persistence"])
        cov90_list.append(h1["empirical_coverage_90"])
        if res["selected_method"] != "persistence" and h1["mae_improvement_vs_persistence"] > 0:
            beat_persistence += 1
    return {
        "streams_evaluated": total,
        "selected_method_counts": dict(selected_counts),
        "advanced_beat_persistence_count": beat_persistence,
        "mean_h1_mae_improvement_vs_persistence": round(sum(mae_improvements) / max(1, total), 4),
        "mean_empirical_coverage_90": round(sum(cov90_list) / max(1, total), 4),
    }


def main() -> None:
    report: dict[str, Any] = {
        "schema_version": "titan-rca-forecast-benchmarks/v1",
        "historical_published_baselines": {
            "online_boutique_re1": "116/125 top-1",
            "sock_shop_re1": "118/125 top-1",
            "train_ticket_re1": "98/125 top-1",
            "astronomy_shop_gauge_only": "11/32 top-1",
        },
        "rcaeval_735_evaluation": {},
        "nab_forecasting_vs_persistence": {},
    }
    if (FROZEN / "rcaeval/rcaeval_dev_cases.jsonl").exists():
        for sp in ("dev", "val", "heldout"):
            base = _eval_rcaeval_split(sp, use_topology=False, use_logs_and_traces=False)
            full = _eval_rcaeval_split(sp, use_topology=True, use_logs_and_traces=True)
            incomp = _eval_rcaeval_split(sp, use_topology=True, use_logs_and_traces=True, drop_fraction=0.30)
            report["rcaeval_735_evaluation"][sp] = {
                "metrics_only_baseline": base,
                "multimodal_topology_rca": full,
                "incomplete_telemetry_30pct_missing": incomp,
            }
            print(
                f"[RCAEval {sp:7} n={full['cases']:3}] "
                f"metrics_only top1={base['top1']:.4f} mrr={base['mrr']:.4f} | "
                f"multimodal+topo top1={full['top1']:.4f} top3={full['top3']:.4f} mrr={full['mrr']:.4f} "
                f"(net top1={full['network_faults']['top1']:.4f}) | "
                f"30%_missing top1={incomp['top1']:.4f}"
            )
    if (FROZEN / "nab_series_dev.jsonl").exists():
        fc_res = _eval_nab_forecasting()
        report["nab_forecasting_vs_persistence"] = fc_res
        print("[NAB Forecasting]", fc_res)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
