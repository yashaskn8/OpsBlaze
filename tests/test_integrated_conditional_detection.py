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
