"""Current invocation lineage, missing dependency evidence and scoped local diagnoses."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def rec(kind, service, payload, *, source=None, availability="OBSERVED", observed=NOW):
    return build_evidence_record(
        source_kind=kind, target_service=service, source_id=source or kind,
        observed_at=observed, ingested_at=NOW, payload=payload, availability=availability,
    )


def rejection_records(*, missing_child=False, mismatch_id=False, local_log=False, old_capture=False):
    capture_time = NOW - timedelta(seconds=10) if old_capture else NOW
    p, c = "caller-call", "child-call"
    metric = rec("timeseries_metrics", "caller", {
        "attempted_sample_count": 1, "completed_sample_count": 0, "contract_failures": 0,
        "functional_observations": [], "execution_observations": [{
            "trial_id": p, "operation": "dispatch", "outcome": "DEPENDENCY_FAILURE",
            "dependency_attempts": [{
                "call_id": "outbound-attempts", "service": "child",
                "attempts": [{"span_id": "other-id" if mismatch_id else c, "outcome": "FAILED"}],
            }],
        }],
    }, observed=capture_time)
    spans = [{
        "trace_id": "observed-request", "span_id": p, "parent_span_id": None, "service": "caller",
        "started_ns": 0, "ended_ns": 30, "status_code": 503, "outcome": "dependency_rejection",
        "child_span_ids": [c], "failed_dependency_span_ids": [c], "contract_violations": 0,
    }]
    if not missing_child:
        spans.append({
            "trace_id": "observed-request", "span_id": c, "parent_span_id": p, "service": "child",
            "started_ns": 5, "ended_ns": 20, "status_code": 503, "outcome": "other_failure",
            "child_span_ids": [], "failed_dependency_span_ids": [], "contract_violations": 0,
        })
    trace = rec("distributed_traces", "caller", {"spans": spans}, observed=capture_time)
    health = rec("service_health", "caller", {"status_code": 503, "healthy": False})
    logs = rec("application_logs", "caller", {
        "total_lines": 1, "error_count": 1, "error_ratio": 1.0,
        "error_categories": {"local_error" if local_log else "upstream": 1},
    }, observed=capture_time)
    missing = rec("service_health", "child", {}, availability="MISSING")
    graph = rec("service_dependencies", "caller", {"edges": [["caller", "child"]]})
    return [metric, trace, health, logs, missing, graph]


@pytest.mark.parametrize("missing_child", [False, True])
def test_observed_rejection_does_not_invent_a_local_caller_or_hidden_root(missing_child):
    rows = rejection_records(missing_child=missing_child)
    report = analyze_operational_evidence(rows, now=NOW)
    assert report.decision == "ABSTAIN" and not report.root_causes and not report.recommendations
    assert "UNRESOLVED_PROPAGATION_ORIGIN" in report.abstention_reasons
    symptom, = [h for h in report.hypotheses if h.service == "caller" and h.fault_class == "application_failure"]
    assert symptom.role == "SYMPTOM" and symptom.temporal_precedence == "observed_dependency_rejection_not_local_origin"
    unresolved, = report.evidence_summary["unresolved_observed_dependency_rejections"]
    assert unresolved["observed_failed_dependencies"] == ["child"]
    assert unresolved["dependencies_missing_child_observation"] == (["child"] if missing_child else [])
    assert rows[0].evidence_id in unresolved["supporting_evidence_ids"]
    assert rows[1].evidence_id in unresolved["supporting_evidence_ids"]


def test_independent_measured_typed_root_survives_unresolved_rejection_without_recovery_authority():
    rows = rejection_records(missing_child=True)
    lock = rec("postgresql_observation", "independent", {
        "reachable": True, "contended": True, "lock_waiting_queries": 3, "ungranted_locks": 2,
    })
    report = analyze_operational_evidence([*rows, lock], now=NOW)
    root, = report.root_causes
    assert root["service"] == "independent" and root["fault_class"] == "database_contention"
    assert report.evidence_summary["root_set_complete"] is False
    assert report.evidence_summary["root_set_scope"] == "observed_dependency_rejection_incomplete_cause"
    assert not report.recommendations


@pytest.mark.parametrize("change", ["missing_trace", "mismatched_trial", "local_log_error", "older_capture"])
def test_no_caller_suppression_without_actual_matching_rejection_scope(change):
    rows = rejection_records(
        mismatch_id=change == "mismatched_trial", local_log=change == "local_log_error",
        old_capture=change == "older_capture",
    )
    if change == "missing_trace":
        rows = [r for r in rows if r.source_kind != "distributed_traces"]
    report = analyze_operational_evidence(rows, now=NOW)
    # Unbound observations cannot erase the incumbent local candidate.
    assert not report.evidence_summary.get("unresolved_observed_dependency_rejections")
    assert {r["service"] for r in report.root_causes} == {"caller"}


def test_governed_queue_scope_cannot_be_bypassed_by_unscoped_legacy_flag():
    profile = rec("resource_queue_metrics", "service", {
        "queue_measurement_available": True, "queue_capacity": 2, "enqueue_attempt_count": 3,
        "blocked_enqueue_count": 1, "failed_enqueue_count": 1, "queue_depth": 2,
        "queue_wait_ms": 5, "saturated": True,
    }, source="ops.resources")
    unscoped = rec("resource_queue_metrics", "service", {"saturated": True})
    report = analyze_operational_evidence([profile, unscoped], now=NOW, calibrator=lambda _: .9)
    root, = report.root_causes
    assert root["scope"] == "observed_local_queue_admission_failure"
    assert root["incident_cause_certificate"] is False
    assert root["supporting_evidence_ids"] == [profile.evidence_id]
    assert root["calibrated_probability"] is None
    assert not report.recommendations


def test_two_native_sqlite_failures_at_one_service_do_not_manufacture_two_physical_roots(tmp_path):
    from tests.test_native_sqlite_capacity_detection import actual_page_budget
    from tests.test_pinned_typed_local_evidence import code_from_actual_locked_insert

    _, full = actual_page_budget(tmp_path / "bounded.sqlite", True)
    busy = code_from_actual_locked_insert(tmp_path / "busy.sqlite")
    observed = rec("timeseries_metrics", "store", {
        "attempted_sample_count": 2, "completed_sample_count": 0, "contract_failures": 0,
        "functional_observations": [], "execution_observations": [
            {"trial_id": "local-" + str(code), "operation": "insert", "outcome": "EXCEPTION",
             "exception_type": "OperationalError", "database_engine": "sqlite",
             "sqlite_errorcode": code, "dependency_attempts": []}
            for code in (full, busy)
        ],
    })
    report = analyze_operational_evidence([observed], now=NOW)
    root, = report.root_causes
    assert root["fault_class"] == "database_contention"
    assert root["scope"] == "observed_local_database_concurrency_failure"
    capacity, = [h for h in report.hypotheses if h.fault_class == "resource_pressure"]
    assert capacity.role == "INSUFFICIENT_EVIDENCE"
    assert capacity.temporal_precedence == "verified_local_database_capacity_failure"
    assert not report.recommendations and not report.multi_fault_detected
