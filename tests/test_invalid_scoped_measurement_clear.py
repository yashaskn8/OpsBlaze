"""Explicit invalid local evidence never counts as a clear status."""
import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from tests.test_pinned_typed_local_evidence import NOW, compact_pg, q_payload, receipt


@pytest.mark.parametrize("malformed", [
    q_payload(failed_enqueue_count=3),
    q_payload(queue_depth=3),
    q_payload(queue_wait_ms=False),
    compact_pg(lock_waiting_queries=3, contended=False),
])
def test_invalid_explicit_scope_blocks_service_or_cross_service_clear(malformed):
    for service in (malformed.target_service, "other"):
        green = receipt("service_health", {"status_code": 200, "healthy": True}, service)
        out = analyze_operational_evidence([green, malformed], now=NOW)
        assert out.decision == "ABSTAIN"
        assert "INVALID_SCOPED_TYPED_MEASUREMENT" in out.abstention_reasons
        assert out.evidence_summary["invalid_scoped_typed_measurement_ids"] == [malformed.evidence_id]
        assert not out.root_causes and not out.recommendations


def test_invalid_scoped_measurement_does_not_hide_independent_direct_fault():
    malformed = q_payload(failed_enqueue_count=3)
    db = receipt("postgresql_observation", {
        "reachable": True, "contended": True, "lock_waiting_queries": 2,
    }, "independent")
    report = analyze_operational_evidence([malformed, db], now=NOW)
    root, = report.root_causes
    assert root["service"] == "independent" and root["fault_class"] == "database_contention"
    assert report.evidence_summary["invalid_scoped_typed_measurement_ids"] == [malformed.evidence_id]
    assert all(r.target_service == "independent" for r in report.recommendations)


def test_historical_unscoped_queue_clear_unchanged():
    green = receipt("service_health", {"status_code": 200, "healthy": True})
    old = receipt("resource_queue_metrics", {"saturated": False})
    out = analyze_operational_evidence([green, old], now=NOW)
    assert out.decision == "NO_FAULT_CONFIRMED"
    assert "invalid_scoped_typed_measurement_ids" not in out.evidence_summary
