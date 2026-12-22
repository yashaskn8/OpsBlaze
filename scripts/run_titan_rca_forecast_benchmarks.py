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


def _rank_rcaeval_case(
    case: dict[str, Any],
    arr_dir: Path,
    *,
    use_topology: bool,
    use_logs_and_traces: bool,
    drop_fraction: float = 0.0,
) -> dict[str, Any]:
    """Score one frozen blind RCAEval case using OpsBlaze's production multimodal causal ranker."""
    npz = np.load(arr_dir / Path(case["npz_file"]).name, allow_pickle=False)
    cols = [str(c) for c in npz["cols"].tolist()]
    pre_len = int(npz["pre_len"][0])
    mat = npz["data"]
    candidates = case["candidate_services"]

    # Deterministic incomplete-telemetry ablation when drop_fraction > 0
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


def _eval_rcaeval_split(split: str, *, use_topology: bool, use_logs_and_traces: bool, drop_fraction: float = 0.0) -> dict[str, Any]:
    rca_dir = FROZEN / "rcaeval"
    cases = _load_jsonl(rca_dir / f"rcaeval_{split}_cases.jsonl")
    ans_map = {a["anon_id"]: a for a in _load_jsonl(rca_dir / f"rcaeval_{split}_answers.jsonl")}
    arr_dir = rca_dir / "arrays"

    t0 = time.perf_counter()
    top1 = top3 = top5 = 0
    mrr_sum = 0.0
    covered = 0
    selective_correct = 0
    by_dataset: dict[str, list[int | None]] = defaultdict(list)
    by_fault: dict[str, list[int | None]] = defaultdict(list)
    net_ranks: list[int | None] = []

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
        if r is not None:
            top1 += r <= 1
            top3 += r <= 3
            top5 += r <= 5
            mrr_sum += 1.0 / r
        if not res["abstain"]:
            covered += 1
            selective_correct += int(r == 1)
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

    by_fault_agg = {k: _agg(v) for k, v in sorted(by_fault.items())}
    worst_fault = min(by_fault_agg.items(), key=lambda kv: kv[1]["top1"])[0] if by_fault_agg else None

    return {
        "split": split,
        "cases": n,
        "top1": round(top1 / max(1, n), 4),
        "top3": round(top3 / max(1, n), 4),
        "top5": round(top5 / max(1, n), 4),
        "mrr": round(mrr_sum / max(1, n), 4),
        "coverage": round(covered / max(1, n), 4),
        "selective_top1_accuracy": round(selective_correct / max(1, covered), 4),
        "selective_risk": round(1.0 - (selective_correct / max(1, covered)), 4),
        "worst_fault_family": worst_fault,
        "network_faults": _agg(net_ranks),
        "by_dataset": {k: _agg(v) for k, v in sorted(by_dataset.items())},
        "by_fault": by_fault_agg,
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
    sel_maes: list[float] = []
    pers_maes: list[float] = []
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
        sel_maes.append(h1["backtest_mae"])
        pers_maes.append(h1["persistence_mae"])
        if res["selected_method"] != "persistence" and h1["mae_improvement_vs_persistence"] > 0:
            beat_persistence += 1
    diffs = [p - s for p, s in zip(pers_maes, sel_maes) if abs(p - s) > 1e-12]
    wilcoxon_p = float(wilcoxon(diffs, alternative="greater").pvalue) if diffs else 1.0
    return {
        "streams_evaluated": total,
        "selected_method_counts": dict(selected_counts),
        "advanced_beat_persistence_count": beat_persistence,
        "mean_h1_mae_improvement_vs_persistence": round(sum(mae_improvements) / max(1, total), 4),
        "mean_empirical_coverage_90": round(sum(cov90_list) / max(1, total), 4),
        "wilcoxon_mae_improvement_p_value": round(wilcoxon_p, 10),
        "statistically_significant_alpha_001": bool(wilcoxon_p < 0.01),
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
