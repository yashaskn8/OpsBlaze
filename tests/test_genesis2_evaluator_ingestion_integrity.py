"""Blind adapter safety, partial evidence, and service-attribution contracts.

Local mechanism fixtures rather than held benchmark cases or accuracy claims.
"""

import csv
import hashlib
import json
import math
import os
import subprocess

import pytest

from backend.evaluation import rcaeval_blind as blind
from backend.evaluation.multimodal_rca import rank_multimodal_case

BASE_POLICY = {
    "window": 3,
    "horizon": 3,
    "persistence": 2,
    "threshold": 2.0,
    "relative_floor": 0.01,
    "floor": 0.1,
}
DEPENDENCY_POLICY = {
    **BASE_POLICY,
    "strategy": "dependency_sustained_shift",
    "window_mode": "standard",
}
TASK = {
    "schema_version": 1,
    "case_id": "case-a",
    "dataset": "fixture",
    "inject_time": 3,
    "standard_window": {"start": 0, "end": 6},
    "files": {"metrics": "metrics.csv", "traces": "traces.csv"},
    "candidate_indicators": ["db_cpu", "api_cpu"],
    "candidate_services": ["api", "db"],
}
RAW = b"time,db_cpu,api_cpu\n0,1,1\n1,1,1\n2,1,1\n3,8,1\n4,8,1\n5,8,1\n"
TRACE = b"traceID,spanID,parentSpanID,serviceName\nt,p,,api\nt,c,p,db\n"


def _run(tmp_path, tasks, policy=DEPENDENCY_POLICY):
    tmp_path.mkdir(parents=True, exist_ok=True)
    raw = json.dumps({
        "schema_version": 1, "dataset": TASK["dataset"],
        "n_cases": len(tasks), "case_ids": list(tasks),
    }).encode()
    (tmp_path / "manifest.json").write_bytes(raw)
    out = tmp_path / "result.jsonl"
    blind.run(tmp_path, out, hashlib.sha256(raw).hexdigest(), policy)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    return [(r["case_id"], r["ranks"], json.loads(r["reasoning"])) for r in rows]


def _case(root, name=TASK["case_id"], task=None):
    case = root / "cases" / name
    case.mkdir(parents=True)
    (case / "task.json").write_text(json.dumps(task or {**TASK, "case_id": name}))
    (case / "metrics.csv").write_bytes(RAW)
    return case


@pytest.mark.parametrize("relative", ["../case-b/traces.csv", "unrelated.csv"])
def test_other_trace_files_cannot_be_admitted_by_a_blind_case(tmp_path, relative):
    task = {**TASK, "files": {**TASK["files"], "traces": relative}}
    case = _case(tmp_path, task=task)
    (case / "unrelated.csv").write_bytes(TRACE)
    other = _case(tmp_path, "case-b")
    (other / "traces.csv").write_bytes(TRACE)
    rows = _run(tmp_path, ["case-a", "case-b"])
    assert [r[0] for r in rows] == ["case-a", "case-b"]
    assert rows[0][1] == ["db_cpu"]
    assert rows[0][2]["trace_input_state"] == "unusable"
    assert rows[0][2]["trace_edges"] == 0
    assert "trace_input_sha256" not in rows[0][2]
    assert rows[1][2]["trace_edges"] == 1


def test_symlinked_case_directory_does_not_alias_another_cases_evidence(tmp_path):
    real = _case(tmp_path, "case-b", task=TASK)
    (real / "traces.csv").write_bytes(TRACE)
    alias = tmp_path / "cases" / "case-a"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or exc.winerror != 1314:
            raise
        # Windows without the symlink privilege still supports directory junctions.
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "New-Item -ItemType Junction -Path case-a -Target (Resolve-Path case-b).Path -ErrorAction Stop"],
            cwd=alias.parent, check=True, capture_output=True, timeout=20,
        )
    assert alias.samefile(real)
    [(cid, ranks, meta)] = _run(tmp_path, ["case-a"])
    assert cid == "case-a" and ranks == []
    assert meta["state"] == "UNUSABLE_CASE"
    assert "metrics_sha256" not in meta


def test_nested_nonobject_case_retains_roster_and_next_independent_case(tmp_path):
    bad = _case(tmp_path)
    (bad / "task.json").write_text("[" * 5000 + "0" + "]" * 5000)
    _case(tmp_path, "case-b")
    rows = _run(tmp_path, ["case-a", "case-b"])
    assert [r[0] for r in rows] == ["case-a", "case-b"]
    assert rows[0][1] == [] and rows[0][2]["state"] == "UNUSABLE_CASE"
    assert rows[1][1] == ["db_cpu"] and rows[1][2]["state"] == "RANKED"


def test_nested_metadata_in_an_otherwise_valid_task_is_quarantined(tmp_path):
    case = _case(tmp_path)
    normal = json.dumps(TASK)
    nested = '{"extra":' + "[" * 5000 + "0" + "]" * 5000 + "," + normal[1:]
    (case / "task.json").write_text(nested)
    [(cid, ranks, meta)] = _run(tmp_path, ["case-a"])
    assert cid == "case-a" and ranks == []
    assert meta["state"] == "UNUSABLE_CASE"
    assert "metrics_sha256" not in meta


@pytest.mark.parametrize("levels,expected", [(31, "RANKED"), (32, "UNUSABLE_CASE")])
def test_task_container_budget_is_independent_of_decoder_limit(tmp_path, levels, expected):
    extra = "[{}]" * 100
    for i in range(levels):
        extra = [extra] if i % 2 else {"child": extra}
    _case(tmp_path, task={**TASK, "extra": extra})
    _case(tmp_path, "case-b")
    rows = _run(tmp_path, ["case-a", "case-b"])
    assert [r[2]["state"] for r in rows] == [expected, "RANKED"]


@pytest.mark.parametrize("raw", [
    b"time,time,db_cpu,api_cpu\n" + b"".join(
        f"{i},{10+i},{1 if i<3 else 8},1\n".encode() for i in range(6)
    ),
    RAW.replace(b"3,8,1", b"3.00000000000000000001,8,1"),
    RAW.replace(b"3,8,1", b'3,"8"x,1'),
])
def test_ambiguous_or_nonintegral_metric_coordinates_never_rank(raw):
    with pytest.raises((ValueError, csv.Error), match="timestamp|header|expected after"):
        blind.rank_case(TASK, raw, BASE_POLICY)


def test_exact_decimal_integral_and_reordered_metrics_preserve_rank():
    records = RAW.splitlines()
    raw = b"\n".join([records[0], *reversed(records[1:])]) + b"\n"
    raw = raw.replace(b"3,8,1", b"3.000,8,1").replace(b"2,1,1", b"2e0,1,1")
    assert blind.rank_case(TASK, raw, BASE_POLICY) == blind.rank_case(TASK, RAW, BASE_POLICY)


@pytest.mark.parametrize("raw,problem", [
    (b"traceID,spanID,parentSpanID,serviceName,serviceName\nt,p,,api,db\nt,c,p,db,api\n", "identity"),
    (TRACE.replace(b"t,p,,api", b"\xff,p,,api").replace(b"t,c,p,db", b"\xfe,c,p,db"), "UTF-8 collision"),
    (TRACE + b'tail,p,,"api"x\n', "malformed quote"),
])
def test_invalid_full_dependency_csv_cannot_create_topology(raw, problem):
    ranks, meta = blind.rank_case(TASK, RAW, DEPENDENCY_POLICY, traces_raw=raw)
    assert ranks == ["db_cpu"], problem
    assert meta["trace_edges"] == 0 and meta["trace_input_state"] == "invalid_csv", problem


def test_full_dependency_rows_only_link_known_same_trace_ids_and_bound_budget():
    malformed = (b"traceID,spanID,parentSpanID,serviceName\n"
                 b"t,p,,api\nshort\n,p,,api\nt,c,p,db\nt,d,c,db\n"
                 b"new,p,,unknown\nnew,c,p,api\n")
    assert blind.extract_service_dependencies_from_traces(
        malformed, ["api", "db"]
    ) == [["api", "db"]]
    assert blind.extract_service_dependencies_from_traces(
        malformed, ["api", "db"], max_rows=3
    ) == []


def test_prefix_corruption_before_cut_is_not_an_unfinished_final_record():
    raw = TRACE + b't,p,,"api"x\n' + b'last,p,,"cut'
    ranks, meta = blind.rank_case(
        TASK, RAW, DEPENDENCY_POLICY, traces_raw=raw, trace_complete=False,
    )
    assert ranks == ["db_cpu"]
    assert meta["trace_edges"] == 0 and meta["trace_input_state"] == "invalid_csv"


def test_incomplete_trace_header_has_no_dependency():
    assert blind.extract_service_dependencies_from_traces(b"\n") == []
    assert blind.extract_service_dependencies_from_traces(
        TRACE.splitlines()[0], trace_complete=False
    ) == []


def test_request_latency_missing_operation_bad_clocks_and_invalid_durations_are_not_samples():
    rows = [
        "time,traceID,spanID,serviceName,parentSpanID,duration,operationName",
        "0,t,p,api,,1000,root",
        "wrong,t,bad-time,db,p,1000,op",
        "0,t,no-op,db,p,1000,",
        "0,t,non-number,db,p,no,op",
        "0,t,nonfinite,db,p,nan,op",
        "0,t,nonpositive,db,p,0,op",
        "0,t,valid,db,p,1000,op",
        "0,t,blank-parent,db,,1000,op",
        "0,t,local,api,p,1000,op",
        "0,t,foreign,other,p,1000,op",
    ]
    diagnostics = {}
    result = blind._read_request_bytes(
        ("\n".join(rows) + "\n").encode(), ["api", "db"], (0, 3, 6),
        100, diagnostics, latency=True,
    )
    assert result == ("complete", [["api", "db"]], 0, set())
    assert diagnostics["linked_spans"] == 6
    assert diagnostics["in_window_spans"] == 5
    assert diagnostics["usable_spans"] == 1


@pytest.mark.parametrize("mutate,error", [
    ({"candidate_indicators": ["db_cpu", "db_cpu"]}, "candidate vocabulary"),
    ({"inject_time": True}, "declared observation"),
    ({"standard_window": {"start": 3, "end": 6}}, "outside declared"),
])
def test_bad_task_window_and_identity_rejected(mutate, error):
    with pytest.raises(ValueError, match=error):
        blind.rank_case({**TASK, **mutate}, RAW, BASE_POLICY)


def test_sustained_window_missing_and_unusable_observations_preserved():
    policy = {**DEPENDENCY_POLICY, "strategy": "sustained_shift"}
    altered = RAW.replace(b"1,1,1", b",1,1").replace(b"2,1,1", b"2,1,NaN")
    # A missing required baseline row makes both channels unscorable; no
    # fabricated one-second observations from an empty time coordinate.
    ranks, meta = blind.rank_case(TASK, altered, policy)
    assert ranks == [] and meta["unusable_indicators"] == 2
    altered = RAW.replace(b"3,8,1", b"3,8,bad").replace(b"4,8,1", b"4,8,NaN")
    ranks, meta = blind.rank_case(TASK, altered, policy)
    assert ranks == ["db_cpu"] and meta["unusable_indicators"] == 1


@pytest.mark.parametrize("policy,error", [
    ({**BASE_POLICY, "window_mode": "unknown"}, "unsupported window mode"),
    ({**BASE_POLICY, "strategy": "unknown"}, "unsupported ranking strategy"),
    ({**DEPENDENCY_POLICY, "window_mode": "fixed"}, "incomplete analysis time grid"),
])
def test_direct_rank_refuses_invalid_policy_or_missing_fixed_grid(policy, error):
    raw = RAW
    if policy.get("window_mode", "fixed") == "fixed":
        raw = RAW.replace(b"4,8,1\n", b"")
    with pytest.raises(ValueError, match=error):
        blind.rank_case(TASK, raw, policy)


def test_empty_standard_window_is_not_healthy_telemetry():
    with pytest.raises(ValueError, match="empty analysis"):
        blind.rank_case(TASK, b"time,db_cpu,api_cpu\n30,1,1\n", DEPENDENCY_POLICY)


def test_unrelated_precomputed_evidence_does_not_dominate_or_inflate_coverage():
    def run(metrics, counts):
        return rank_multimodal_case(
            candidates=["api"], series_by_column={},
            precomputed_metrics=(metrics, counts),
            log_summary={"api": {"anomalous_traffic_drop": True, "log_drop_ratio": 0.8}},
        )
    baseline = run({"api": (5, 1, "cpu")}, {"api": 2})
    polluted = run(
        {"api": (5, 1, "cpu"), "other": (99, 0, "metric")},
        {"api": 2, "other": 8},
    )
    assert polluted == baseline


def test_unrepresentable_metric_does_not_destroy_independent_local_evidence():
    healthy_inputs = {"api_cpu": ([1.0]*6, [5.0]*6)}
    baseline = rank_multimodal_case(candidates=["api", "db"], series_by_column=healthy_inputs)
    result = rank_multimodal_case(
        candidates=["api", "db"],
        series_by_column={**healthy_inputs, "db_cpu": ([-1e308]*6, [1e308]*6)},
    )
    assert result == baseline


def test_fusion_without_topology_still_discounts_late_isolated_disk_but_bounds_change():
    names = ["api", "db", "late"]
    args = {
        "candidates": names, "series_by_column": {},
        "precomputed_metrics": ({"db": (8, 0, "cpu"), "late": (7, 100, "disk")}, {"db": 2}),
        "log_summary": {"db": {"anomalous_traffic_drop": True, "log_drop_ratio": .8}},
        "use_topology": False,
    }
    plain = rank_multimodal_case(**args)
    changed = rank_multimodal_case(**args, change_services={"api", "db"})
    a = {h["service"]: h for h in plain["hypotheses"]}
    b = {h["service"]: h for h in changed["hypotheses"]}
    assert a["late"]["metric_score"] < 5.0 * math.log1p(7)
    assert b["api"] == a["api"]
    assert b["db"]["score"] == pytest.approx(a["db"]["score"] + 2)
    assert "recent_change" in b["db"]["evidence"]


def test_rich_fusion_abstention_distinguishes_weak_and_tied_evidence():
    weak = rank_multimodal_case(
        candidates=["api"], series_by_column={},
        log_summary={"api": {"err_surge_ratio": 3.0}},
    )
    assert weak["abstain"] and weak["abstain_reason"] == "insufficient_anomaly_evidence"
    log = {"anomalous_traffic_drop": True, "log_drop_ratio": 0.9}
    tied = rank_multimodal_case(
        candidates=["api", "db"], series_by_column={},
        log_summary={"api": log, "db": log},
    )
    assert tied["abstain"] and tied["abstain_reason"] == "ambiguous_competing_hypotheses"
