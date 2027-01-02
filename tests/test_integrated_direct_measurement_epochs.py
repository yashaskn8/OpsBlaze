"""Current direct point evidence, disputed mechanisms and scoped local DB failures."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def receipt(kind, payload, *, age=0, source="sensor", revision=None, service="work", availability="OBSERVED", ingested=NOW):
    return build_evidence_record(
        source_kind=kind, target_service=service, source_id=source, target_version=revision,
        observed_at=NOW - timedelta(seconds=age), ingested_at=ingested, availability=availability,
        payload=payload,
    )


QUEUE_CLEAR = {"saturated": False}
QUEUE_FULL = {"saturated": True, "queue_wait_ms": 500, "queue_depth": 80}
DB_CLEAR = {"reachable": True, "contended": False}
DB_LOCK = {"reachable": True, "contended": True, "lock_waiting_queries": 3}

PINNED_QUEUE_FULL = {
    "queue_capacity": 4, "queue_depth": 4, "enqueue_attempt_count": 3,
    "blocked_enqueue_count": 2, "failed_enqueue_count": 1,
    "queue_wait_ms": 5, "saturated": True,
}
PINNED_QUEUE_CLEAR = {
    "queue_capacity": 4, "queue_depth": 1, "enqueue_attempt_count": 3,
    "blocked_enqueue_count": 0, "failed_enqueue_count": 0,
    "queue_wait_ms": 0, "saturated": False,
}


@pytest.mark.parametrize("kind,clear,fault,cause", [
    ("resource_queue_metrics", QUEUE_CLEAR, QUEUE_FULL, "resource_pressure"),
    ("postgresql_observation", DB_CLEAR, DB_LOCK, "database_contention"),
    ("deployment_config_change", {"config_mismatch": False, "change_detected": False},
     {"config_mismatch": True, "expected_version": "v1", "observed_version": "v2"}, "configuration_mismatch"),
])
def test_measured_new_positive_epoch_is_not_refuted_by_earlier_clear(kind, clear, fault, cause):
    past = receipt(kind, clear, age=30)
    current = receipt(kind, fault)
    for rows in ([past, current], [current, past]):
        out = analyze_operational_evidence(rows, now=NOW)
        assert out.decision == "RECOMMEND_RECOVERY"
        root, = out.root_causes
        assert root["fault_class"] == cause
        assert root["supporting_evidence_ids"] == [current.evidence_id]
        assert out.evidence_summary["superseded_direct_evidence_ids"] == [past.evidence_id]


@pytest.mark.parametrize("mode", ["same_time", "other_source", "other_revision", "new_clear", "weak", "new_missing"])
def test_ambiguous_or_unquantified_head_cannot_clear_direct_conflict(mode):
    old = receipt("resource_queue_metrics", QUEUE_CLEAR, age=0 if mode == "same_time" else 40)
    new = receipt(
        "resource_queue_metrics", {"saturated": True} if mode == "weak" else QUEUE_FULL,
        source="different" if mode == "other_source" else "sensor",
        revision="other" if mode == "other_revision" else None,
        age=45 if mode == "new_clear" else 10 if mode == "new_missing" else 0,
        ingested=NOW - timedelta(seconds=5) if mode == "new_missing" else NOW,
    )
    rows = [old, new]
    if mode == "new_missing":
        rows.append(receipt("resource_queue_metrics", {}, age=5, availability="UNAVAILABLE"))
    out = analyze_operational_evidence(rows, now=NOW)
    assert out.decision == "ABSTAIN" and not out.root_causes and not out.recommendations
    assert "CONFLICTING_DIRECT_MEASUREMENTS" in out.abstention_reasons


def test_generic_health_and_logs_cannot_bypass_actual_direct_disagreement():
    positive = receipt("resource_queue_metrics", PINNED_QUEUE_FULL, source="probe-a")
    negative = receipt("resource_queue_metrics", PINNED_QUEUE_CLEAR, source="probe-b")
    health = receipt("service_health", {"status_code": 503, "healthy": False})
    logs = receipt("application_logs", {
        "total_lines": 50, "error_count": 5, "error_ratio": .1, "error_categories": {"internal_error": 5},
    })
    out = analyze_operational_evidence([positive, negative, health, logs], now=NOW)
    assert out.decision == "ABSTAIN" and not out.root_causes
    assert not out.recommendations
    assert "CONFLICTING_DIRECT_MEASUREMENTS" in out.abstention_reasons


def test_compatible_independent_typed_fault_survives_disputed_secondary():
    positive = receipt("resource_queue_metrics", PINNED_QUEUE_FULL, source="probe-a")
    negative = receipt("resource_queue_metrics", PINNED_QUEUE_CLEAR, source="probe-b")
    db = receipt("postgresql_observation", DB_LOCK)
    health = receipt("service_health", {"status_code": 503, "healthy": False})
    logs = receipt("application_logs", {
        "total_lines": 50, "error_count": 5, "error_ratio": .1, "error_categories": {"internal_error": 5},
    })
    report = analyze_operational_evidence([positive, negative, db, health, logs], now=NOW)
    root, = report.root_causes
    assert root["fault_class"] == "database_contention" and db.evidence_id in root["supporting_evidence_ids"]
    assert report.evidence_summary["root_set_complete"] is False
    assert report.evidence_summary["root_set_scope"] == "unresolved_direct_measurement_conflict"
    disputed, = [h for h in report.hypotheses if h.fault_class == "resource_pressure"]
    assert disputed.role == "INSUFFICIENT_EVIDENCE"
    assert positive.evidence_id in disputed.supporting_evidence_ids
    assert negative.evidence_id in disputed.contradictory_evidence_ids
    assert not any(r["fault_class"] == "resource_pressure" for r in report.contributing_factors)


def test_actual_sqlite_concurrency_failure_is_scoped_no_postgresql_repair(tmp_path):
    from tests.test_pinned_typed_local_evidence import (
        code_from_actual_locked_insert,
        metric_exception,
    )

    code = code_from_actual_locked_insert(tmp_path / "isolated.sqlite")
    observed = metric_exception(code)
    out = analyze_operational_evidence([observed], now=observed.ingested_at, calibrator=lambda _: .9)
    root, = out.root_causes
    assert root["fault_class"] == "database_contention"
    assert root["scope"] == "observed_local_database_concurrency_failure"
    assert root["incident_cause_certificate"] is False
    assert root["supporting_evidence_ids"] == [observed.evidence_id]
    assert root["calibrated_probability"] is None
    assert not out.recommendations


def test_pinned_queue_admission_does_not_inflate_incumbent_root_ranking():
    from tests.test_pinned_typed_local_evidence import NOW as queue_now
    from tests.test_pinned_typed_local_evidence import q_payload
    from tests.test_pinned_typed_local_evidence import receipt as pinned_receipt

    candidate = q_payload()
    legacy = pinned_receipt("resource_queue_metrics", {
        k: v for k, v in candidate.payload.items()
        if k not in {"queue_capacity", "enqueue_attempt_count", "blocked_enqueue_count", "failed_enqueue_count"}
    })
    cfg = pinned_receipt("deployment_config_change", {
        "config_mismatch": True, "change_detected": True,
    })
    incumbent = analyze_operational_evidence([legacy, cfg], now=queue_now)
    upgraded = analyze_operational_evidence([candidate, cfg], now=queue_now)
    assert upgraded.root_causes == incumbent.root_causes
    assert upgraded.recommendations == incumbent.recommendations
    assert upgraded.root_causes[0]["fault_class"] == "configuration_mismatch"
    assert upgraded.contributing_factors[0]["ordinal_score"] == incumbent.contributing_factors[0]["ordinal_score"]
