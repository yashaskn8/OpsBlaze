"""Controlled qualification of repeated health polls vs independent evidence."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 12, 19, tzinfo=UTC)


def poll(index, *, service="orders", healthy=False, **fields):
    return build_evidence_record(
        source_kind="service_health",
        target_service=service,
        source_id="periodic-health",
        observed_at=NOW - timedelta(seconds=index),
        payload={
            "status_code": 200 if healthy else 503,
            "healthy": healthy,
            "latency_ms": 12 + index,
            "body_fields": fields,
        },
    )


@pytest.mark.parametrize("number_of_polls", [2, 4, 8])
@pytest.mark.parametrize("hint", [{"database": "timeout"}, {"database": "contended"}])
def test_repeated_weak_database_hint_does_not_become_a_supported_cause(number_of_polls, hint):
    polls = [poll(i, **hint) for i in range(number_of_polls)]
    report = analyze_operational_evidence(polls, now=NOW)
    assert report.decision == "ABSTAIN"
    assert report.root_causes == report.recommendations == ()
    assert report.evidence_summary["fresh_valid"] == number_of_polls


@pytest.mark.parametrize("number_of_polls", [6, 8, 12])
def test_repeated_caller_hint_does_not_become_an_application_failure(number_of_polls):
    report = analyze_operational_evidence(
        [poll(i, dependency="down") for i in range(number_of_polls)], now=NOW,
    )
    assert report.decision == "ABSTAIN"
    assert report.root_causes == report.recommendations == ()


@pytest.mark.parametrize("number_of_polls", [1, 2, 7])
def test_independently_observed_database_contention_remains_a_supported_cause(number_of_polls):
    polls = [poll(i, database="contended") for i in range(number_of_polls)]
    database = build_evidence_record(
        source_kind="postgresql_observation", target_service="orders", source_id="database-check",
        observed_at=NOW, payload={"reachable": True, "contended": True, "lock_waiting_queries": 2},
    )
    report = analyze_operational_evidence([*polls, database], now=NOW)
    assert report.decision == "RECOMMEND_RECOVERY"
    assert [r["fault_class"] for r in report.root_causes] == ["database_contention"]
    root = report.root_causes[0]
    assert root["service"] == "orders"
    assert database.evidence_id in root["supporting_evidence_ids"]
    assert set(root["supporting_evidence_ids"]) & {p.evidence_id for p in polls}
    assert root["ordinal_score"] == 7.0
    assert not any(rec.auto_execute for rec in report.recommendations)


@pytest.mark.parametrize("number_of_polls", [1, 3, 8])
def test_repeated_healthy_measurements_never_create_a_suspect(number_of_polls):
    report = analyze_operational_evidence(
        [poll(i, healthy=True) for i in range(number_of_polls)], now=NOW,
    )
    assert report.decision == "NO_FAULT_CONFIRMED"
    assert report.hypotheses == report.root_causes == report.recommendations == ()
