"""A generic error response, error log and slow request can describe one event."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.probes.read_only_collectors import (
    collect_log_evidence,
    collect_metrics_evidence,
)

NOW = datetime(2026, 3, 1, tzinfo=UTC)


def receipt(kind, payload, *, service="checkout", age=0, availability="OBSERVED"):
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=service, payload=payload,
        observed_at=NOW - timedelta(seconds=age), ingested_at=NOW, availability=availability,
    )


def generic_errors():
    return [
        receipt("service_health", {"status_code": 503, "healthy": False}),
        collect_log_evidence("checkout", [{"level": "ERROR"}], observed_at=NOW, ingested_at=NOW),
        collect_metrics_evidence("checkout", {"latency": ([100.] * 20, [160.] * 20)}, observed_at=NOW),
    ]


@pytest.mark.parametrize("kind, payload, cause", [
    ("resource_queue_metrics", {"saturated": True, "pool_utilization": .91}, "resource_pressure"),
    ("deployment_config_change", {"config_mismatch": True}, "configuration_mismatch"),
    ("postgresql_observation", {"reachable": True, "lock_waiting_queries": 2}, "database_contention"),
])
def test_generic_effects_do_not_hide_a_direct_fault_or_a_second_root(kind, payload, cause):
    witness = receipt(kind, payload)
    errors = generic_errors()
    dependency = receipt("service_dependencies", {"edges": [["checkout", "inventory"]]})
    outage = receipt("service_health", {"transport_error": "Timeout"}, service="inventory")
    for extras in ([], [dependency, outage]):
        expected = {("checkout", cause)}
        if extras:
            expected.add(("inventory", "dependency_unavailable"))
        for symptoms in (errors[:2], errors[::2], errors[1:], errors):
            rows = [witness, *symptoms, *extras]
            for records in (rows, rows[::-1]):
                result = analyze_operational_evidence(records, now=NOW)
                assert {(r["service"], r["fault_class"]) for r in result.root_causes} == expected
                root = next(r for r in result.root_causes if r["service"] == "checkout")
                assert root["supporting_evidence_ids"] == [witness.evidence_id]
                assert all(not r.auto_execute for r in result.recommendations)
                assert result.multi_fault_detected == bool(extras)


def test_absent_or_disputed_local_mechanisms_do_not_displace_generic_application_evidence():
    errors = generic_errors()[:2]
    normal = receipt("resource_queue_metrics", {"saturated": False})
    saturated = {"saturated": True, "cpu_utilization": .99}
    clear_db = receipt("postgresql_observation", {"reachable": True, "contended": False})
    disputed_db = receipt("postgresql_observation", {"reachable": True, "contended": True})
    for extras in (
        [], [normal], [normal, receipt("resource_queue_metrics", saturated)],
        [receipt("resource_queue_metrics", saturated, age=301)],
        [receipt("resource_queue_metrics", saturated, availability="UNAVAILABLE")],
        [receipt("deployment_config_change", {"change_detected": True, "config_mismatch": False,
                                              "changed_at": (NOW - timedelta(seconds=90)).isoformat()})],
        [clear_db], [clear_db, disputed_db, receipt("resource_queue_metrics", saturated)],
    ):
        result = analyze_operational_evidence([*errors, *extras], now=NOW, onset_time=NOW)
        root, = result.root_causes
        assert root["fault_class"] == "application_failure"
        assert root["ordinal_score"] == 7.0
        assert set(root["supporting_evidence_ids"]) == {record.evidence_id for record in errors}
