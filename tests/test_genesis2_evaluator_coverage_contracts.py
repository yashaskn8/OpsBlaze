"""Additional evaluator integrity/semantics controls, not benchmark efficacy fixtures."""

import hashlib
import json
import sys

import pytest

from backend.evaluation import rcaeval_blind as blind
from backend.evaluation.multimodal_rca import rank_multimodal_case

POLICY = {
    "window": 3,
    "horizon": 3,
    "persistence": 2,
    "threshold": 2.0,
    "relative_floor": 0.01,
    "floor": 0.1,
}
TASK = {
    "schema_version": 1,
    "case_id": "fixture-0001",
    "dataset": "fixture",
    "inject_time": 3,
    "standard_window": {"start": 0, "end": 6},
    "files": {"metrics": "metrics.csv"},
    "candidate_indicators": ["db_cpu", "api_cpu"],
}
RAW = b"time,db_cpu,api_cpu\n0,1,1\n1,1,1\n2,1,1\n3,8,1\n4,8,1\n5,8,1\n"


def test_no_candidate_does_not_synthesize_root():
    r = rank_multimodal_case(
        candidates=[], series_by_column={"external_cpu": ([1.0] * 6, [99.0] * 6)}
    )
    assert r["ranking"] == [] and not r["hypotheses"]
    assert r["abstain"] and r["confidence"] == 0 and r["evidence_quality"] == 0


def test_localized_trace_fusion_with_bounded_service_evidence_and_external_edges():
    trace = {
        "service_stats": {
            "db": {
                "pre_spans": 40,
                "post_spans": 3,
                "pre_errors": 1,
                "post_errors": 3,
                "pre_p90_us": 1000,
                "post_p90_us": 20000,
            }
        },
        "edges": [["api", "db"], ["db", "db"], ["external", "db"], ["api"]],
    }
    r = rank_multimodal_case(
        candidates=["api", "db"], series_by_column={}, trace_summary=trace
    )
    assert r["ranking"][0] == "db" and not r["abstain"]
    db = r["hypotheses"][0]
    assert db["trace_score"] > 0 and all(
        s in " ".join(db["evidence"])
        for s in ("trace_error_surge", "trace_p90_jump", "trace_span_drop")
    )
    assert len(r["ranking"]) == 2


def test_mesh_wide_trace_storm_preserves_metric_only_rank_and_evidence():
    names = ["api", "db", "cache", "worker"]
    trace = {
        "service_stats": {
            s: {"pre_spans": 40, "post_spans": 40, "pre_errors": 0, "post_errors": 10}
            for s in names
        }
    }
    metric = {"db_cpu": ([1.0] * 10, [4.0] * 10)}
    plain = rank_multimodal_case(candidates=names, series_by_column=metric)
    storm = rank_multimodal_case(
        candidates=names,
        series_by_column=metric,
        trace_summary=trace,
        log_summary={
            s: {"anomalous_error_surge": True, "err_surge_ratio": 99} for s in names
        },
    )
    assert (
        storm["ranking"] == plain["ranking"]
        and storm["confidence"] == plain["confidence"]
    )
    assert storm["fusion_mode"] == "incumbent_metric_fallback_high_entropy_storm"


def test_precomputed_partial_metric_counts_remain_safe_when_local_evidence_exists():
    r = rank_multimodal_case(
        candidates=["api", "db"],
        series_by_column={},
        precomputed_metrics=({"db": (8.0, 1, "cpu")}, {"db": 1}),
        log_summary={"db": {"anomalous_error_surge": True, "err_surge_ratio": 6}},
    )
    assert r["ranking"][0] == "db"
    assert (
        next(h for h in r["hypotheses"] if h["service"] == "api")["metric_score"] == 0
    )


@pytest.mark.parametrize(
    "raw,problem",
    [
        (RAW.replace(b"3,8,1", b"3,8"), "invalid or oversized"),
        (RAW.replace(b"3,8,1", b"3.5,8,1"), "invalid metric timestamp"),
        (RAW.replace(b"3,8,1", b"2,8,1"), "duplicate timestamp"),
        (RAW.replace(b"db_cpu", b"renamed_cpu"), "vocabulary"),
    ],
)
def test_invalid_metrics_table_never_produces_rank(raw, problem):
    with pytest.raises(ValueError, match=problem):
        blind.rank_case(TASK, raw, POLICY)


def test_bad_cell_is_unusable_not_imputed_and_other_indicators_retained():
    r, c = blind.rank_case(TASK, RAW.replace(b"4,8,1", b"4,8,unknown"), POLICY)
    assert r == ["db_cpu"] and c["unusable_indicators"] == 1


@pytest.mark.parametrize(
    "payload,state",
    [
        (
            b"traceID,spanID,parentSpanID,serviceName,statusCode,startTime\ntrace,s1,,api,200,0\ntrace,s2,s1,db\n",
            "invalid_csv",
        ),
        (b"\xff\xfe", "invalid_csv"),
        (b"traceID,spanID,serviceName,parentSpanID\n", "unsupported_schema"),
    ],
)
def test_full_optional_trace_admission_refuses_bad_rows_without_health_claim(
    tmp_path, payload, state
):
    f = tmp_path / "traces.csv"
    f.write_bytes(payload)
    report = blind._read_full_request_trace(f, ["api", "db"], (0, 3, 6), {})
    assert report == (state, [], 0, set())


def test_full_optional_missing_trace_is_distinct_from_well_formed_empty(tmp_path):
    assert blind._read_full_request_trace(
        tmp_path / "absent.csv", ["api"], (0, 3, 6), {}
    ) == ("unreadable", [], 0, set())


@pytest.mark.parametrize(
    "extra",
    [
        {"onset_window": "yes"},
        {"persistence_mask": True},
        {"packet_counters": True},
        {"trace_failures": True},
        {"trace_latency": True},
        {"dep_weight": -1},
    ],
)
def test_incompatible_policy_fails_before_any_task_io(tmp_path, extra):
    with pytest.raises(ValueError):
        blind.run(tmp_path, tmp_path / "out", "a" * 64, {**POLICY, **extra})
    assert not (tmp_path / "out").exists()


def test_blind_cli_preserves_bad_case_metadata_and_model_policy(tmp_path, monkeypatch):
    root = tmp_path / "tasks"
    case = root / "cases" / TASK["case_id"]
    case.mkdir(parents=True)
    (case / "task.json").write_text(json.dumps({**TASK, "dataset": "wrong-dataset"}))
    (case / "metrics.csv").write_bytes(RAW)
    manifest = json.dumps(
        {
            "schema_version": 1,
            "dataset": "fixture",
            "n_cases": 1,
            "case_ids": [TASK["case_id"]],
        }
    ).encode()
    (root / "manifest.json").write_bytes(manifest)
    out = tmp_path / "pred.jsonl"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "rcaeval_blind",
            "--tasks",
            str(root),
            "--manifest-sha256",
            hashlib.sha256(manifest).hexdigest(),
            "--output",
            str(out),
            "--strategy",
            "sustained_shift",
            "--window-mode",
            "standard",
            "--window",
            "3",
            "--horizon",
            "3",
            "--persistence",
            "2",
            "--threshold",
            "2",
            "--relative-floor",
            ".01",
            "--floor",
            ".1",
            "--respect-sample-gaps",
            "--directional-shift",
        ],
    )
    blind.main()
    row = json.loads(out.read_text())
    assert row["ranks"] == [] and row["model"].endswith("-directional")
    assert json.loads(row["reasoning"])["state"] == "UNUSABLE_CASE"
