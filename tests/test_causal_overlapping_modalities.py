"""Overlapping source snapshots are not independent causal corroboration."""
from datetime import UTC, datetime, timedelta
from itertools import permutations

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


def receipt(kind, idx, payload, *, service="orders"):
    return build_evidence_record(
        source_kind=kind, source_id=f"collector-{kind}-{idx}",
        evidence_id=f"{service}-{kind}-{idx}", target_service=service,
        observed_at=NOW - timedelta(seconds=idx), ingested_at=NOW,
        payload=payload,
    )


@pytest.mark.parametrize("indicator", ["request_latency", "cpu_utilization", "db_query_time"])
def test_weak_metric_snapshots_cannot_cross_causal_recovery_bar(indicator):
    payload = {"anomalous": True, "max_shift_score": 3.0,
               "earliest_onset_offset": 6.0, "indicator_scores": {indicator: {"score": 3.0}}}
    rows = [receipt("timeseries_metrics", i, payload) for i in range(5)]
    one = analyze_operational_evidence(rows[:1], now=NOW)
    assert one.decision == "ABSTAIN"
    for records in (rows, list(reversed(rows)), [rows[0]] * 5):
        out = analyze_operational_evidence(records, now=NOW)
        assert out.decision == "ABSTAIN"
        assert out.recommendations == ()
        assert out.evidence_summary["fresh_valid"] == len(records)


@pytest.mark.parametrize("kind,payloads,cause,score", [
    ("postgresql_observation", [
        {"reachable": True, "contended": True, "max_lock_wait_seconds": 1},
        {"reachable": True, "contended": True, "max_lock_wait_seconds": 5},
        {"reachable": True, "lock_waiting_queries": 1, "max_lock_wait_seconds": 0},
    ], "database_contention", 7.0),
    ("postgresql_observation", [{"reachable": False}] * 3, "dependency_unavailable", 5.0),
    ("resource_queue_metrics", [
        {"saturated": True}, {"saturated": True, "cpu_utilization": 0.92},
        {"saturated": True, "pool_utilization": 1.0},
    ], "resource_pressure", 5.0),
    ("timeseries_metrics", [
        {"anomalous": True, "max_shift_score": value, "indicator_scores": {"db_lock": {"score": value}}}
        for value in (8.0, 12.0, 9.0)
    ], "database_contention", 3.5),
])
def test_strong_same_modality_preserves_max_strength_and_all_distinct_citations(kind, payloads, cause, score):
    rows = [receipt(kind, i, payload) for i, payload in enumerate(payloads)]
    for order in permutations(rows):
        out = analyze_operational_evidence(order, now=NOW)
        assert out.decision == "RECOMMEND_RECOVERY"
        assert [(r["fault_class"], r["ordinal_score"]) for r in out.root_causes] == [(cause, score)]
        assert set(out.root_causes[0]["supporting_evidence_ids"]) == {r.evidence_id for r in rows}
        assert out.recommendations[0].auto_execute is False


def test_independent_modalities_and_services_remain_distinct():
    db = receipt("postgresql_observation", 0, {"reachable": True, "contended": True})
    db_metric_payload = {"anomalous": True, "max_shift_score": 8.0,
                         "indicator_scores": {"db_lock": {"score": 8.0}}}
    cpu = receipt("resource_queue_metrics", 0, {"saturated": True, "cpu_utilization": 1.0}, service="billing")
    metrics = [receipt("timeseries_metrics", i, db_metric_payload) for i in range(3)]
    out = analyze_operational_evidence([db, cpu, *metrics], now=NOW)
    assert out.multi_fault_detected is True
    assert {(r["service"], r["fault_class"], r["ordinal_score"]) for r in out.root_causes} == {
        ("orders", "database_contention", 8.2), ("billing", "resource_pressure", 5.0),
    }
    assert all(not r.auto_execute for r in out.recommendations)
