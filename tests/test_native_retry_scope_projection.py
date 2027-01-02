"""A native attempt is neither a whole-incident root nor a proven recovery.

These development controls isolate the public report and downstream authority,
using the same receipt population for standalone, ambiguous and bound retry cases.
Native event acquisition itself is independently exercised in the existing
test_native_postgres_terminal_detection and governed PostgreSQL profile suites.
"""

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.diagnosis_scope import incomplete_scope_reasons
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.recovery_planner import build_recovery_plan
from backend.investigator.runtime_causal import (
    _actionable_report_roots,
    _report_to_workbench_hypotheses,
)
from tests.test_native_postgres_terminal_detection import (
    NOW,
    aggregate,
    healthy,
    metric,
    returned,
    trace,
)

NATIVE_PAIRS = (
    ("55P03", "LockNotAvailableError"),
    ("40P01", "DeadlockDetectedError"),
    ("40001", "SerializationError"),
)


def _independent_resource_fault():
    queue = build_evidence_record(
        source_kind="resource_queue_metrics", source_id="queue", target_service="worker",
        payload={"saturated": True, "queue_depth": 80, "queue_wait_ms": 100, "cpu_utilization": .95},
        evidence_id="queue", observed_at=NOW, ingested_at=NOW,
    )
    bad_health = build_evidence_record(
        source_kind="service_health", source_id="liveness", target_service="worker",
        payload={"status_code": 503, "healthy": False},
        evidence_id="worker-health", observed_at=NOW, ingested_at=NOW,
    )
    return queue, bad_health


def _parent_service_retry_observation(*, service="store", failed="tx", retry="retry"):
    return build_evidence_record(
        source_kind="timeseries_metrics", source_id="observed-caller", target_service="caller",
        payload={
            "attempted_sample_count": 1, "completed_sample_count": 1, "contract_failures": 0,
            "functional_observations": [
                {"trial_id": "parent", "operation": "request", "expected": 1, "actual": 1},
            ],
            "execution_observations": [
                {"trial_id": "parent", "operation": "request", "outcome": "RETURNED",
                 "dependency_attempts": [{"call_id": "actual-call", "service": service, "attempts": [
                     {"span_id": failed, "outcome": "FAILED"}, {"span_id": retry, "outcome": "RETURNED"},
                 ]}]},
            ],
        },
        evidence_id="retry-parent", observed_at=NOW, ingested_at=NOW,
    )


def _retry_trace():
    # Acquired complete trace binds the exact parent and both observed native
    # attempts, with failed attempt ending before the successful retry starts.
    return build_evidence_record(
        source_kind="distributed_traces", source_id="request-trace", target_service="caller",
        payload={"spans": [
            {"trace_id": "request", "span_id": "parent", "parent_span_id": None,
             "service": "caller", "started_ns": 0, "ended_ns": 100,
             "status_code": 200, "outcome": "success", "child_span_ids": ["tx", "retry"],
             "failed_dependency_span_ids": [], "contract_violations": 0},
            {"trace_id": "request", "span_id": "tx", "parent_span_id": "parent",
             "service": "store", "started_ns": 10, "ended_ns": 30,
             "status_code": 503, "outcome": "local_exception", "child_span_ids": [],
             "failed_dependency_span_ids": [], "contract_violations": 0},
            {"trace_id": "request", "span_id": "retry", "parent_span_id": "parent",
             "service": "store", "started_ns": 40, "ended_ns": 75,
             "status_code": 200, "outcome": "success", "child_span_ids": [],
             "failed_dependency_span_ids": [], "contract_violations": 0},
        ]},
        evidence_id="retry-trace", observed_at=NOW, ingested_at=NOW,
    )


def _analyze(*rows):
    return analyze_operational_evidence(rows, now=NOW, include_compositional_findings=True)


def _root_keys(report):
    return {(x["service"], x["fault_class"]) for x in report.root_causes}


def _blocked_whole_authority(report):
    assert not report.recommendations
    assert not _actionable_report_roots(report)
    result = build_recovery_plan(report, tenant_id="owner", incident_id="local-test", approval_present=True)
    assert result.decision == "BLOCKED" and not result.steps
    output = _report_to_workbench_hypotheses(report, target_id="store", allow_recommendations=True)
    assert not any("recommendation" in row for row in output)


@pytest.mark.parametrize("pair", NATIVE_PAIRS)
def test_standalone_native_fault_not_erased_by_healthy_liveness(pair):
    result = _analyze(metric(pair), healthy())
    assert _root_keys(result) == {("store", "database_contention")}
    assert result.root_causes[0]["scope"] == "observed_local_postgresql_concurrency_failure"
    assert result.root_causes[0]["incident_cause_certificate"] is False
    assert result.evidence_summary["postgresql_terminal_observations"][0]["sqlstate"] == pair[0]
    assert result.evidence_summary["root_set_complete"] is False
    _blocked_whole_authority(result)


@pytest.mark.parametrize("pair", NATIVE_PAIRS)
@pytest.mark.parametrize("sibling", (False, True))
def test_unlinked_mixed_native_attempts_block_whole_health_and_action(pair, sibling):
    # A failed invocation and a return from another trial of the same operation
    # are compatible with both recovery and a separate standalone fault.
    mixed = aggregate(metric(pair), returned(tid="retry"))
    result = _analyze(mixed, healthy(), *(_independent_resource_fault() if sibling else ()))
    assert result.decision != "NO_FAULT_CONFIRMED"
    assert result.evidence_summary["root_set_complete"] is False
    assert result.evidence_summary["unresolved_postgresql_attempts"]
    assert incomplete_scope_reasons(result.evidence_summary)
    assert _root_keys(result) == ({("worker", "resource_pressure")} if sibling else set())
    if not sibling:
        assert result.decision == "ABSTAIN"
    _blocked_whole_authority(result)


@pytest.mark.parametrize("pair", NATIVE_PAIRS)
def test_bound_recovered_attempt_does_not_hide_independently_measured_fault(pair):
    # The exact captured call group, not matching operation names or an
    # independent completion, binds the failed attempt to a successful retry.
    mixed = aggregate(metric(pair), returned(tid="retry"))
    result = _analyze(mixed, _parent_service_retry_observation(), _retry_trace(),
                      healthy(), *_independent_resource_fault())
    assert _root_keys(result) == {("worker", "resource_pressure")}
    assert not result.evidence_summary.get("unresolved_postgresql_attempts")
    assert not result.evidence_summary.get("postgresql_terminal_observations")
    assert result.evidence_summary["recovered_postgresql_attempts"]
    assert result.evidence_summary["root_set_complete"] is False
    # This was not a surviving native terminal root. The independent measured
    # fault remains visible, but a retry cannot grant whole-incident authority.
    _blocked_whole_authority(result)


@pytest.mark.parametrize("pair", NATIVE_PAIRS)
def test_bound_recovered_attempt_cannot_prove_whole_incident_health(pair):
    mixed = aggregate(metric(pair), returned(tid="retry"))
    result = _analyze(mixed, _parent_service_retry_observation(), _retry_trace(), healthy())
    assert not _root_keys(result)
    assert result.decision == "ABSTAIN"
    assert not result.evidence_summary.get("unresolved_postgresql_attempts")
    assert result.evidence_summary["recovered_postgresql_attempts"]
    assert result.evidence_summary["root_set_complete"] is False
    _blocked_whole_authority(result)


@pytest.mark.parametrize("pair", NATIVE_PAIRS)
def test_parent_retry_claim_without_acquired_trace_remains_unresolved(pair):
    mixed = aggregate(metric(pair), returned(tid="retry"))
    result = _analyze(mixed, _parent_service_retry_observation(), healthy())
    assert result.decision == "ABSTAIN"
    assert not _root_keys(result)
    assert result.evidence_summary["unresolved_postgresql_attempts"]
    assert not result.evidence_summary.get("recovered_postgresql_attempts")
    assert incomplete_scope_reasons(result.evidence_summary)
    _blocked_whole_authority(result)


@pytest.mark.parametrize("pair", NATIVE_PAIRS)
@pytest.mark.parametrize("sibling", (False, True))
def test_separate_parent_claim_cannot_silently_clear_measured_native_failure(pair, sibling):
    # The child's standalone measured failure is real, but the separate parent
    # claims a subsequent successful retry without any acquired child return
    # or complete trace. The contested terminal disposition is unresolved;
    # neither parent claim nor absence of a mixed aggregate proves recovery.
    result = _analyze(metric(pair), _parent_service_retry_observation(), healthy(),
                      *(_independent_resource_fault() if sibling else ()))
    assert result.decision != "NO_FAULT_CONFIRMED"
    assert result.evidence_summary["root_set_complete"] is False
    observed = result.evidence_summary["unresolved_postgresql_attempts"]
    assert any(row["service"] == "store" and row["trial_id"] == "tx"
               and row["sqlstate"] == pair[0]
               and row["reason"] == "CLAIMED_RETRY_WITHOUT_BOUND_FINAL_OUTCOME"
               for row in observed)
    assert not result.evidence_summary.get("recovered_postgresql_attempts")
    assert incomplete_scope_reasons(result.evidence_summary)
    assert _root_keys(result) == ({("worker", "resource_pressure")} if sibling else set())
    if not sibling:
        assert result.decision == "ABSTAIN"
    _blocked_whole_authority(result)


@pytest.mark.parametrize("pair", NATIVE_PAIRS)
def test_failed_request_lineage_preserves_native_root_despite_other_return(pair):
    mixed = aggregate(metric(pair), returned(tid="retry"))
    result = _analyze(mixed, trace("store", "local_exception"), healthy())
    assert _root_keys(result) == {("store", "database_contention")}
    assert result.root_causes[0]["incident_cause_certificate"] is False
    assert not result.evidence_summary.get("unresolved_postgresql_attempts")
    _blocked_whole_authority(result)
