"""Integrated detection boundary for replayed conditional local operations."""
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 1, tzinfo=UTC)
SCOPE = "observed_operation_given_realized_inputs"


def record(kind, service, payload, *, source_id=None):
    return build_evidence_record(
        source_kind=kind, source_id=source_id or kind, target_service=service,
        observed_at=NOW, ingested_at=NOW, payload=payload,
    )


def operation(svc, *, actual=8, expected=7, operands=(3, 4), source_kind="timeseries_metrics", source_id=None):
    trial = "observed-operation-" + svc
    return record(source_kind, svc, {
        "attempted_sample_count": 1, "completed_sample_count": 1,
        "contract_failures": int(actual != expected),
        "functional_observations": [{
            "trial_id": trial, "operation": "sum", "expected": expected, "actual": actual,
            "equality_contract": {"operator": "sum", "operands": list(operands)},
        }],
        "execution_observations": [{
            "trial_id": trial, "operation": "sum", "outcome": "RETURNED", "dependency_attempts": [],
        }],
    }, source_id=source_id)


def healthy(svc):
    return record("service_health", svc, {"status_code": 200, "healthy": True})


def test_replayed_value_failure_is_integrated_even_when_http_is_successful():
    observation = operation("calc")
    rep = analyze_operational_evidence([observation, healthy("calc")], now=NOW, calibrator=lambda _: .99)
    root, = rep.root_causes
    assert root["service"] == "calc" and root["fault_class"] == "application_failure"
    assert root["scope"] == SCOPE and root["incident_cause_certificate"] is False
    assert observation.evidence_id in root["supporting_evidence_ids"]
    assert root["calibrated_probability"] is None
    assert not rep.recommendations
    assert rep.evidence_summary["root_set_complete"] is False
    assert any(h.temporal_precedence == "verified_conditional_local_operation_failure"
               for h in rep.hypotheses if h.service == "calc")


@pytest.mark.parametrize("kwargs", [
    {"actual": 7},  # Correct observed computation.
    {"expected": 6},  # Claimed answer disagrees with actual replay.
    {"operands": (True, 4)},  # Booleans cannot masquerade as arithmetic operands.
])
def test_no_scoped_root_without_independently_replayed_mismatch(kwargs):
    rep = analyze_operational_evidence([operation("calc", **kwargs), healthy("calc")], now=NOW)
    assert not rep.root_causes and not rep.recommendations


def test_independent_local_mismatches_survive_dependency_topology():
    records = [operation("parent"), operation("child"), healthy("parent"), healthy("child"),
               record("service_dependencies", "graph", {"edges": [["parent", "child"]]})]
    rep = analyze_operational_evidence(records, now=NOW)
    assert {r["service"] for r in rep.root_causes if r["scope"] == SCOPE} == {"parent", "child"}
    assert not rep.recommendations
    assert rep.multi_fault_detected and rep.evidence_summary["root_set_complete"] is False


def test_stronger_typed_direct_mechanism_remains_primary():
    queue = record("resource_queue_metrics", "calc", {
        "saturated": True, "pool_utilization": .98, "queue_depth": 110, "queue_wait_ms": 300,
    })
    rep = analyze_operational_evidence([operation("calc"), queue], now=NOW)
    root, = rep.root_causes
    assert root["fault_class"] == "resource_pressure"
    assert "scope" not in root
    assert root["supporting_evidence_ids"] == [queue.evidence_id]


def test_scoped_root_does_not_override_global_integrity_gate():
    good = operation("calc")
    bad = replace(healthy("other"), sha256="0" * 64)
    rep = analyze_operational_evidence([good, bad], now=NOW)
    assert rep.decision == "ABSTAIN"
    assert not rep.root_causes and not rep.recommendations
    assert "CORRUPTED_EVIDENCE_DIGEST" in rep.abstention_reasons


def test_runtime_arithmetic_requires_actual_registered_producer_identity():
    good = operation("calc", source_kind="runtime_diagnostics", source_id="ops.runtime")
    invalid = operation("calc", source_kind="runtime_diagnostics", source_id="unregistered")
    assert analyze_operational_evidence([good], now=NOW).root_causes[0]["scope"] == SCOPE
    assert not analyze_operational_evidence([invalid], now=NOW).root_causes


def test_scoped_arithmetic_is_not_refuted_by_typed_primary_or_green_wrapper():
    from backend.investigator.runtime_causal import _report_to_workbench_hypotheses

    measured = operation("calc")
    queue = record("resource_queue_metrics", "calc", {
        "saturated": True, "pool_utilization": .98, "queue_depth": 110, "queue_wait_ms": 300,
    })
    status = healthy("calc")
    before = analyze_operational_evidence([queue, status], now=NOW, calibrator=lambda _: .8)
    after = analyze_operational_evidence([queue, status, measured], now=NOW, calibrator=lambda _: .8)

    assert before.root_causes == after.root_causes
    assert before.recommendations == after.recommendations
    assert before.contributing_factors == after.contributing_factors
    assert not after.multi_fault_detected
    finding, = [h for h in after.hypotheses if h.fault_class == "application_failure"]
    assert finding.role == "INSUFFICIENT_EVIDENCE"  # Incident contribution, not actual value arithmetic.
    assert finding.temporal_precedence == "verified_conditional_local_operation_failure"
    assert finding.supporting_evidence_ids == (measured.evidence_id,)
    assert not finding.contradictory_evidence_ids
    assert finding.calibrated_probability is None and not finding.is_calibrated_probability

    displayed, = [h for h in _report_to_workbench_hypotheses(
        after, target_id="calc", allow_recommendations=True,
    ) if h["cause"] == "application_failure"]
    assert displayed["status"] == "SUPPORTED" and displayed["role"] == "SYMPTOM"
    assert displayed["scope"] == SCOPE and displayed["incident_cause_certificate"] is False
    assert "recommendation" not in displayed


def test_scoped_primary_has_only_operation_witness_not_generic_votes():
    measured = operation("calc")
    health = healthy("calc")
    logs = record("application_logs", "calc", {
        "total_lines": 20, "error_count": 5, "error_ratio": .25,
        "error_categories": {"internal_error": 5},
    })
    out = analyze_operational_evidence([measured, health, logs], now=NOW, calibrator=lambda _: 1.0)
    root, = out.root_causes
    assert root["supporting_evidence_ids"] == [measured.evidence_id]
    assert root["scope"] == SCOPE and root["ordinal_score"] == 4.5
    assert root["calibrated_probability"] is None
    hypothesis = next(h for h in out.hypotheses if h.role == "ROOT_CAUSE")
    assert not hypothesis.contradictory_evidence_ids  # A 200 response does not refute a value mismatch.
    assert not out.recommendations


def test_independent_typed_mechanisms_and_recovery_remain_identical():
    measured = operation("calc")
    queue = record("resource_queue_metrics", "calc", {
        "saturated": True, "pool_utilization": .97, "queue_depth": 90, "queue_wait_ms": 500,
    })
    lock = record("postgresql_observation", "calc", {
        "reachable": True, "contended": True, "lock_waiting_queries": 5, "max_lock_wait_seconds": 4,
    })
    before = analyze_operational_evidence([queue, lock, healthy("calc")], now=NOW)
    after = analyze_operational_evidence([queue, lock, healthy("calc"), measured], now=NOW)
    # Separate health receipt identifiers are not used by these typed causes.
    assert before.root_causes == after.root_causes
    assert before.recommendations == after.recommendations
    assert before.contributing_factors == after.contributing_factors
    assert {r["fault_class"] for r in after.root_causes} == {"database_contention"}
    assert {r["fault_class"] for r in after.contributing_factors} == {"resource_pressure"}
    assert sum(h.temporal_precedence == "verified_conditional_local_operation_failure" for h in after.hypotheses) == 1


def test_independent_inner_trial_and_failed_transport_preserve_typed_simultaneous_root():
    from tests.test_inner_operation_evidence import NOW as inner_now
    from tests.test_inner_operation_evidence import metric as inner_metric
    from tests.test_inner_operation_evidence import receipt as inner_receipt
    from tests.test_inner_operation_evidence import trace as wrapper_trace

    # The declared application graph does not establish which mechanism
    # caused this request. The actual inner trial and its failed wrapper are
    # independently bound; a different service has directly observed pressure.
    queue = inner_receipt("resource_queue_metrics", "inventory", {
        "saturated": True, "pool_utilization": .98, "queue_depth": 110, "queue_wait_ms": 300,
    }, "queue")
    graph = inner_receipt("service_dependencies", "registry", {
        "edges": [["checkout", "inventory"]],
    }, "graph")
    failure = inner_receipt("service_health", "checkout", {
        "status_code": 503, "healthy": False,
    }, "health")
    rows = [queue, graph, failure, inner_metric(), wrapper_trace()]
    out = analyze_operational_evidence(rows, now=inner_now)
    roots = {r["service"]: r for r in out.root_causes}
    assert set(roots) == {"checkout", "inventory"}
    assert roots["checkout"]["scope"] == SCOPE
    assert roots["checkout"]["supporting_evidence_ids"] == ["metric", "trace"]
    assert roots["inventory"]["fault_class"] == "resource_pressure"
    assert [r.target_service for r in out.recommendations] == ["inventory"]

    # Removing the actual wrapper receipt leaves the typed diagnosis intact;
    # the newly asserted local inner operation cannot be independently bound.
    missing = analyze_operational_evidence(rows[:-1], now=inner_now)
    assert {r["service"] for r in missing.root_causes} == {"inventory"}
    assert [r.target_service for r in missing.recommendations] == ["inventory"]
