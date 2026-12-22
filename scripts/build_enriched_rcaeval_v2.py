"""Build versioned RCAEval v2 enriched feature cache & OMEGA IX failure/loss audits.

Preserves `.venv/opsblaze-native/eval-datasets/frozen/rcaeval/` completely untouched.
Writes oracle-independent enriched v2 features (keyed strictly by `anon_id`) to
`.venv/opsblaze-native/eval-datasets/frozen/rcaeval_v2/` with SHA-256 digests, and
emits:
- `docs/engineering/TITAN_OMEGA_IX_FAILURE_ROOT_CAUSE_MATRIX.json` (all 30 RE3-TT cases)
- `docs/engineering/TITAN_OMEGA_IX_TELEMETRY_INFORMATION_LOSS_AUDIT.json`

Run via isolated pyarrow environment (zero new production dependencies):
    uv run --no-project --with pyarrow --with numpy python scripts/build_enriched_rcaeval_v2.py
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.enriched_rca_features import (  # noqa: E402
    extract_enriched_log_features,
    extract_enriched_trace_features,
)
from backend.evaluation.multimodal_rca import (  # noqa: E402
    _log_anomaly_evidence,
    _trace_anomaly_evidence,
    rank_multimodal_case,
)

FROZEN_V1 = ROOT / ".venv/opsblaze-native/eval-datasets/frozen/rcaeval"
RAW_HF = ROOT / ".venv/opsblaze-native/eval-datasets/rcaeval/hf_cases"
FROZEN_V2 = ROOT / ".venv/opsblaze-native/eval-datasets/frozen/rcaeval_v2"
OUT_MATRIX = ROOT / "docs/engineering/TITAN_OMEGA_IX_FAILURE_ROOT_CAUSE_MATRIX.json"
OUT_LOSS = ROOT / "docs/engineering/TITAN_OMEGA_IX_TELEMETRY_INFORMATION_LOSS_AUDIT.json"


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _iter_log_rows(log_path: Path):
    tbl = pq.read_table(log_path, columns=["timestamp", "container_name", "message"])
    for t_raw, svc, msg in zip(
        tbl["timestamp"].to_pylist(),
        tbl["container_name"].to_pylist(),
        tbl["message"].to_pylist(),
        strict=False,
    ):
        try:
            ts = float(t_raw)
        except (TypeError, ValueError):
            continue
        if svc:
            yield (ts, str(svc).strip(), str(msg or ""))


def _iter_trace_rows(trace_path: Path):
    schema_cols = pq.read_schema(trace_path).names
    want = ["traceID", "spanID", "parentSpanID", "serviceName", "operationName", "duration"]
    time_col = "startTimeMillis" if "startTimeMillis" in schema_cols else ("startTime" if "startTime" in schema_cols else None)
    if time_col is None:
        return
    scale = 1000.0 if time_col == "startTimeMillis" else 1_000_000.0
    cols = [*want, time_col]
    has_status = "statusCode" in schema_cols
    if has_status:
        cols.append("statusCode")
    tbl = pq.read_table(trace_path, columns=cols)
    status_list = tbl["statusCode"].to_pylist() if has_status else [None] * tbl.num_rows
    for tid, sid, pid, svc, op, dur, raw_t, st in zip(
        tbl["traceID"].to_pylist(),
        tbl["spanID"].to_pylist(),
        tbl["parentSpanID"].to_pylist(),
        tbl["serviceName"].to_pylist(),
        tbl["operationName"].to_pylist(),
        tbl["duration"].to_pylist(),
        tbl[time_col].to_pylist(),
        status_list,
        strict=False,
    ):
        if raw_t is None or not svc:
            continue
        try:
            start_s = float(raw_t) / scale
            dur_us = float(dur) if dur is not None else 0.0
        except (TypeError, ValueError):
            continue
        yield (
            str(tid or ""),
            str(sid or ""),
            str(pid) if pid is not None else None,
            str(svc).strip(),
            str(op or ""),
            start_s,
            dur_us,
            st,
        )


def build_v2_and_audits() -> None:
    FROZEN_V2.mkdir(parents=True, exist_ok=True)
    prov: dict[str, Any] = {
        "schema_version": "rcaeval-enriched-v2-provenance/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "source_frozen_v1": str(FROZEN_V1.relative_to(ROOT)),
        "source_raw_hf": str(RAW_HF.relative_to(ROOT)),
        "v1_preserved_untouched": True,
        "splits": {},
    }

    re3tt_matrix_rows: list[dict[str, Any]] = []
    loss_stats: dict[str, dict[str, Any]] = {}
    t_global = time.perf_counter()

    for split in ("dev", "val", "heldout"):
        cases = _load_jsonl(FROZEN_V1 / f"rcaeval_{split}_cases.jsonl")
        ans_map = {a["anon_id"]: a for a in _load_jsonl(FROZEN_V1 / f"rcaeval_{split}_answers.jsonl")}
        out_path = FROZEN_V2 / f"enriched_{split}.jsonl"
        enriched_count = 0
        raw_log_cases = 0
        raw_trace_cases = 0

        with out_path.open("w", encoding="utf-8", newline="\n") as fh:
            for c in cases:
                aid = c["anon_id"]
                ans = ans_map[aid]
                cid = ans["case_id"]
                ds = ans["dataset"]
                raw_dir = RAW_HF / cid
                cand_set = set(c["candidate_services"])
                log_v2: dict[str, Any] | None = None
                trace_v2: dict[str, Any] | None = None
                has_raw_logs = False
                has_raw_traces = False

                if raw_dir.is_dir() and (raw_dir / "inject_time.txt").is_file():
                    inj = float((raw_dir / "inject_time.txt").read_text(encoding="utf-8").strip())
                    if (raw_dir / "logs.parquet").is_file():
                        has_raw_logs = True
                        raw_log_cases += 1
                        log_v2 = extract_enriched_log_features(
                            _iter_log_rows(raw_dir / "logs.parquet"),
                            inject_time=inj,
                            candidate_services=cand_set,
                        )
                    if (raw_dir / "traces.parquet").is_file():
                        has_raw_traces = True
                        raw_trace_cases += 1
                        trace_v2 = extract_enriched_trace_features(
                            _iter_trace_rows(raw_dir / "traces.parquet"),
                            inject_time=inj,
                            candidate_services=cand_set,
                        )
                    enriched_count += 1

                rec = {
                    "anon_id": aid,
                    "has_raw_logs": has_raw_logs,
                    "has_raw_traces": has_raw_traces,
                    "log_v2": log_v2,
                    "trace_v2": trace_v2,
                }
                fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

                # Collect information-loss summary stats per multimodal dataset
                if has_raw_logs or has_raw_traces:
                    st = loss_stats.setdefault(ds, {
                        "cases": 0,
                        "v1_nonzero_trace_err_cases": 0,
                        "v2_status_code_coverage_mean": 0.0,
                        "v2_root_has_novel_err_template": 0,
                        "v2_root_has_unique_err_template_df1": 0,
                        "v2_root_has_novel_behav_template": 0,
                        "v2_root_has_novel_trace_op": 0,
                        "v2_root_has_local_leaf_trace_err": 0,
                        "v1_root_log_surge_flagged": 0,
                        "v1_starved_drop_services_mean": 0.0,
                    })
                    st["cases"] += 1
                    root = ans["root_cause_service"]
                    v1_ls = (c.get("log_summary") or {}).get(root) or {}
                    v1_ts = (c.get("trace_summary") or {}).get("service_stats") or {}
                    if any(int(v.get("post_errors") or 0) > 0 for v in v1_ts.values()):
                        st["v1_nonzero_trace_err_cases"] += 1
                    if bool(v1_ls.get("anomalous_error_surge")) or float(v1_ls.get("err_surge_ratio") or 0.0) >= 2.5:
                        st["v1_root_log_surge_flagged"] += 1
                    n_starved = sum(
                        1 for v in (c.get("log_summary") or {}).values()
                        if bool(v.get("anomalous_traffic_drop")) and float(v.get("log_drop_ratio") or 0.0) >= 0.65
                    )
                    st["v1_starved_drop_services_mean"] += n_starved
                    if trace_v2:
                        st["v2_status_code_coverage_mean"] += float(trace_v2.get("status_code_coverage", 0.0))
                        rts = (trace_v2.get("service_stats") or {}).get(root) or {}
                        if int(rts.get("novel_ops_count") or 0) > 0:
                            st["v2_root_has_novel_trace_op"] += 1
                        if int(rts.get("local_leaf_post_errors") or 0) >= 3:
                            st["v2_root_has_local_leaf_trace_err"] += 1
                    if log_v2:
                        rls = log_v2.get(root) or {}
                        if int(rls.get("novel_err_templates_count") or 0) > 0:
                            st["v2_root_has_novel_err_template"] += 1
                        if int(rls.get("novel_err_unique_count") or 0) > 0:
                            st["v2_root_has_unique_err_template_df1"] += 1
                        if float(rls.get("novel_behav_idf_score") or 0.0) > 0.0:
                            st["v2_root_has_novel_behav_template"] += 1

                # Build complete 30-case RE3-TT diagnostic matrix
                if ds == "RE3-TT":
                    root = ans["root_cause_service"]
                    cands = c["candidate_services"]
                    npz = np.load(FROZEN_V1 / "arrays" / Path(c["npz_file"]).name, allow_pickle=False)
                    cols = [str(x) for x in npz["cols"].tolist()]
                    pre_len = int(npz["pre_len"][0])
                    mat = npz["data"]
                    series = {
                        col: (mat[:pre_len, j].astype(float).tolist(), mat[pre_len:, j].astype(float).tolist())
                        for j, col in enumerate(cols)
                    }
                    r_m = rank_multimodal_case(
                        candidates=cands, series_by_column=series,
                        log_summary=c.get("log_summary"), trace_summary=c.get("trace_summary"),
                        use_logs_and_traces=False, use_topology=False,
                    )
                    r_mm = rank_multimodal_case(
                        candidates=cands, series_by_column=series,
                        log_summary=c.get("log_summary"), trace_summary=c.get("trace_summary"),
                        use_logs_and_traces=True, use_topology=True,
                    )
                    v1_ls_all = c.get("log_summary") or {}
                    v1_ts_all = (c.get("trace_summary") or {}).get("service_stats") or {}
                    n_starved_drops = sum(
                        1 for s in cands
                        if bool((v1_ls_all.get(s) or {}).get("anomalous_traffic_drop"))
                        and float((v1_ls_all.get(s) or {}).get("log_drop_ratio") or 0.0) >= 0.65
                    )
                    k_log = sum(
                        1 for s in cands
                        if s in v1_ls_all and (bool(v1_ls_all[s].get("anomalous_error_surge")) or float(v1_ls_all[s].get("err_surge_ratio") or 0.0) >= 2.5)
                    )
                    k_tr = sum(1 for s in cands if s in v1_ts_all and _trace_anomaly_evidence(v1_ts_all[s])[0] > 0.0)
                    r_v2_log = (log_v2 or {}).get(root) or {}
                    r_v2_tr = ((trace_v2 or {}).get("service_stats") or {}).get(root) or {}

                    reasons = []
                    if n_starved_drops >= 3:
                        reasons.append(f"mesh_wide_starvation_drop_misattribution({n_starved_drops}_services_given_+8.5_full_weight)")
                    if float((v1_ls_all.get(root) or {}).get("err_surge_ratio") or 0.0) < 2.5 and int(r_v2_log.get("novel_err_templates_count") or 0) > 0:
                        reasons.append("v1_err_surge_threshold_2.5x_masked_novel_root_errors_due_to_baseline_noise")
                    if (trace_v2 or {}).get("status_code_coverage", 0.0) == 0.0:
                        reasons.append("traces_statusCode_100pct_null_and_v1_discarded_per_operation_novelty")
                    if k_log >= 4 or k_tr >= 4:
                        reasons.append(f"global_specificity_suppression(k_log={k_log},k_tr={k_tr})")
                    if not reasons:
                        reasons.append("weak_metric_shift_for_application_code_fault")

                    re3tt_matrix_rows.append({
                        "case_id": cid,
                        "anon_id": aid,
                        "fault_family": ans["fault"],
                        "expected_service": root,
                        "in_candidate_population": root in cands,
                        "candidate_count": len(cands),
                        "metrics_only_predicted": r_m["ranking"][0],
                        "metrics_only_expected_rank": r_m["ranking"].index(root) + 1 if root in r_m["ranking"] else None,
                        "multimodal_v1_predicted": r_mm["ranking"][0],
                        "multimodal_v1_expected_rank": r_mm["ranking"].index(root) + 1 if root in r_mm["ranking"] else None,
                        "dominant_competing_hypothesis": r_mm["hypotheses"][0],
                        "available_evidence_summary": {
                            "metric_columns": len(cols),
                            "v1_log_services": len(v1_ls_all),
                            "v1_trace_services": len(v1_ts_all),
                            "trace_edges": len((trace_v2 or {}).get("edges") or []),
                            "trace_status_code_coverage": (trace_v2 or {}).get("status_code_coverage", 0.0),
                            "starved_drop_services_count": n_starved_drops,
                            "v1_root_log_score": round(_log_anomaly_evidence(v1_ls_all[root])[0], 2) if root in v1_ls_all else 0.0,
                            "v2_root_novel_err_idf": r_v2_log.get("novel_err_idf_score", 0.0),
                            "v2_root_novel_behav_idf": r_v2_log.get("novel_behav_idf_score", 0.0),
                            "v2_root_novel_trace_ops_idf": r_v2_tr.get("novel_ops_idf_score", 0.0),
                        },
                        "failure_explanation": "; ".join(reasons),
                        "proposed_correction": (
                            "Apply cross-mesh IDF to traffic-drop/starvation signals; extract Drain-normalized "
                            "template cross-service IDF (error + cardinality-guarded behavioral); extract "
                            "per-operation trace novelty & self-time; add multi-hop common-callee corroboration "
                            "when callers emit remote-client HTTP/RPC errors."
                        ),
                    })

        prov["splits"][split] = {
            "total_cases": len(cases),
            "enriched_from_raw_parquet": enriched_count,
            "raw_log_cases": raw_log_cases,
            "raw_trace_cases": raw_trace_cases,
            "output_file": str(out_path.relative_to(ROOT)),
            "sha256": _sha256_file(out_path),
        }
        print(f"Built v2 split={split:7s}: total={len(cases)}, enriched={enriched_count} (logs={raw_log_cases}, traces={raw_trace_cases})")

    for ds, st in loss_stats.items():
        n = max(1, st["cases"])
        st["v2_status_code_coverage_mean"] = round(st["v2_status_code_coverage_mean"] / n, 4)
        st["v1_starved_drop_services_mean"] = round(st["v1_starved_drop_services_mean"] / n, 2)

    (FROZEN_V2 / "provenance_v2.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8")

    matrix_doc = {
        "schema_version": "titan-omega-ix-failure-root-cause-matrix/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "contamination_disclosure": "EXPOSED_DIAGNOSTIC_BENCHMARK_NOT_UNSEEN_HOLDOUT",
        "dataset": "RE3-TT",
        "total_cases": len(re3tt_matrix_rows),
        "oracle_independent_candidate_recall": round(
            sum(1 for r in re3tt_matrix_rows if r["in_candidate_population"]) / max(1, len(re3tt_matrix_rows)), 4
        ),
        "baseline_metrics_only_top1": sum(1 for r in re3tt_matrix_rows if r["metrics_only_expected_rank"] == 1),
        "baseline_multimodal_v1_top1": sum(1 for r in re3tt_matrix_rows if r["multimodal_v1_expected_rank"] == 1),
        "baseline_multimodal_v1_top3": sum(
            1 for r in re3tt_matrix_rows if r["multimodal_v1_expected_rank"] is not None and r["multimodal_v1_expected_rank"] <= 3
        ),
        "cases": re3tt_matrix_rows,
    }
    OUT_MATRIX.write_text(json.dumps(matrix_doc, indent=2) + "\n", encoding="utf-8")

    loss_doc = {
        "schema_version": "titan-omega-ix-telemetry-information-loss-audit/v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "v1_preserved_untouched": True,
        "v2_provenance_path": str((FROZEN_V2 / "provenance_v2.json").relative_to(ROOT)),
        "discarded_signals_in_v1": [
            "Individual normalized log templates and cross-service template document frequency (df) needed to separate service-local origin errors (df=1) from mesh-wide propagated exceptions (df>=3).",
            "Log timestamps and per-service onset timing of first novel/surging templates.",
            "Distinction between remote downstream client errors (HTTP 502/503/504, RestClientException, UNAVAILABLE) and local internal exceptions.",
            "Cardinality-guarded non-error behavioral/deployment log template novelty.",
            "OpenTelemetry trace statusCode missingness indicator (statusCode is 100% null across all 30 RE3-TT cases).",
            "Request-level parent-child leaf error localization (failing spans without failing direct children).",
            "Request-level span self-time (span duration minus direct children durations) separating local slowness from downstream wait.",
            "Per-operation (operationName) structural novelty, latency jump, and error-rate delta.",
            "Weighted call-graph edge call counts, error counts, drop ratios, and latency shifts.",
        ],
        "quantitative_comparison_by_dataset": loss_stats,
        "elapsed_s": round(time.perf_counter() - t_global, 2),
    }
    OUT_LOSS.write_text(json.dumps(loss_doc, indent=2) + "\n", encoding="utf-8")
    print(f"\nDONE in {time.perf_counter() - t_global:.1f}s! Loss stats:")
    print(json.dumps(loss_stats, indent=2))


if __name__ == "__main__":
    build_v2_and_audits()
