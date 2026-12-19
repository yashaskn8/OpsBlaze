"""Verify source-time correlation for the operational diagnosis path."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 12, 19, 12, tzinfo=UTC)


def observation(kind, mode, age, *, service="checkout"):
    runtime = {
        "schema": {"process_running": True, "schema_present": False, "database_engine": "sqlite"},
        "stopped": {"process_running": False, "schema_present": None, "database_engine": "sqlite"},
        "healthy": {"process_running": True, "schema_present": True, "database_engine": "sqlite"},
        "postgres": {"process_running": True, "schema_present": False, "database_engine": "postgres"},
    }
    health = {
        "schema": {"status_code": 503, "healthy": False},
        "stopped": {"status_code": None, "healthy": False, "transport_error": "Transport"},
        "healthy": {"status_code": 200, "healthy": True},
    }
    return build_evidence_record(
        source_kind=kind, target_service=service,
        source_id=f"fixture:{kind}", evidence_id=f"{kind}:{mode}:{age}:{service}",
        observed_at=NOW - timedelta(seconds=age),
        ingested_at=NOW, payload=(runtime if kind == "runtime_diagnostics" else health)[mode],
    )


@pytest.mark.parametrize("mode, cause", [("schema", "sqlite_schema"), ("stopped", "service_process_stopped")])
def test_recent_matching_receipts_survive_normal_resampling(mode, cause):
    recent_runtime = observation("runtime_diagnostics", mode, 1)
    duplicate_poll = observation("runtime_diagnostics", mode, 3)
    recent_health = observation("service_health", mode, 2)
    older_healthy = observation("service_health", "healthy", 30)
    rows = [recent_runtime, duplicate_poll, recent_health, older_healthy]
    for records in (rows, rows[::-1]):
        report = analyze_operational_evidence(records, now=NOW, runtime_diagnostics_service="checkout")
        assert report.decision == "RECOMMEND_RECOVERY"
        assert [r["fault_class"] for r in report.root_causes] == [cause]
        assert set(report.root_causes[0]["supporting_evidence_ids"]) == {
            recent_runtime.evidence_id, recent_health.evidence_id,
        }
        assert report.evidence_summary["fresh_valid"] == 4
        assert report.recommendations and not any(r.auto_execute for r in report.recommendations)


@pytest.mark.parametrize("older_kind", ["service_health", "runtime_diagnostics"])
def test_old_receipt_is_not_used_for_the_current_incident_window(older_kind):
    runtime = observation("runtime_diagnostics", "schema", 1)
    health = observation("service_health", "schema", 2)
    old = observation(older_kind, "healthy", 35)
    report = analyze_operational_evidence([old, runtime, health], now=NOW, runtime_diagnostics_service="checkout")
    assert report.decision == "RECOMMEND_RECOVERY"
    assert set(report.root_causes[0]["supporting_evidence_ids"]) == {runtime.evidence_id, health.evidence_id}


@pytest.mark.parametrize("variant", ["health_conflict", "runtime_conflict", "engine_disagreement",
                                     "separated_sources", "unrelated_service", "newest_health"])
def test_conflicting_or_unpaired_evidence_cannot_name_a_runtime_cause(variant):
    health = observation("service_health", "schema", 2)
    runtime = observation("runtime_diagnostics", "schema", 1)
    match variant:
        case "health_conflict":
            rows = [health, runtime, observation("service_health", "healthy", 0)]
        case "runtime_conflict":
            rows = [health, runtime, observation("runtime_diagnostics", "healthy", 0)]
        case "engine_disagreement":
            rows = [health, runtime, observation("runtime_diagnostics", "postgres", 0)]
        case "separated_sources":
            rows = [health, observation("runtime_diagnostics", "schema", 13)]
        case "unrelated_service":
            rows = [health, observation("runtime_diagnostics", "schema", 1, service="inventory")]
        case "newest_health":
            rows = [observation("service_health", "schema", 25),
                    observation("runtime_diagnostics", "schema", 24),
                    observation("service_health", "healthy", 1)]
    report = analyze_operational_evidence(rows, now=NOW, runtime_diagnostics_service="checkout")
    assert report.decision == "ABSTAIN"
    assert report.root_causes == report.recommendations == ()
