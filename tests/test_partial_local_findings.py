"""Exposed specification controls. These are not an independent generalization cohort."""
from datetime import UTC, datetime, timedelta
from itertools import permutations

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 12, 1, 13, tzinfo=UTC)
PG = "postgresql_observation"
RQ = "resource_queue_metrics"
DIRECT = (
    (PG, {"reachable": True, "contended": True, "lock_waiting_queries": 2}, "database_contention"),
    (RQ, {"saturated": True, "pool_utilization": 1.0, "queue_depth": 80, "queue_wait_ms": 123}, "resource_pressure"),
)


def rec(kind, service, payload, *, stamp=0, eid=None, state="OBSERVED", version=None):
    observed = NOW + timedelta(seconds=stamp)
    return build_evidence_record(source_kind=kind, target_service=service, source_id=kind,
                                 observed_at=observed, ingested_at=observed, payload=payload,
                                 availability=state, target_version=version, evidence_id=eid)


def output(rows):
    return analyze_operational_evidence(rows, now=NOW, include_compositional_findings=True)


def partial(report):
    return report.evidence_summary["compositional_findings"]


def locals_for(report):
    return {(x["service"], x["fault_class"]) for x in partial(report)["supported_local_findings"]}


@pytest.mark.parametrize("kind,payload,fault", DIRECT)
def test_remote_stale_primary_does_not_discard_a_supported_local_effect(kind, payload, fault):
    a = rec(kind, "local", payload, eid="direct")
    b = rec("service_health", "remote", {"status_code": 503, "healthy": False}, stamp=-86401)
    incumbent, candidate = analyze_operational_evidence([a,b], now=NOW), output([a,b])
    assert incumbent.decision == candidate.decision == "ABSTAIN"
    assert incumbent.root_causes == candidate.root_causes == ()
    assert incumbent.recommendations == candidate.recommendations == ()
    assert locals_for(candidate) == {("local", fault)}
    assert partial(candidate)["supported_local_findings"][0]["supporting_evidence_ids"] == ["direct"]
    assert partial(candidate)["complete_explanation"] is None
    assert "compositional_findings" not in incumbent.evidence_summary


@pytest.mark.parametrize("kind,payload", [
    (PG, {"reachable": True, "contended": True, "cluster_connection_utilization": 0.96}),
    (PG, {"reachable": True, "contended": True, "shared_ungranted_locks": 3}),
    (PG, {"reachable": True, "contended": True, "lock_waiting_queries": True}),
    (PG, {"reachable": True, "contended": False, "lock_waiting_queries": 2}),
    (RQ, {"saturated": True, "cpu_utilization": .97}),
    (RQ, {"saturated": True, "queue_wait_ms": 123, "pool_utilization": True}),
    ("deployment_config_change", {"change_detected": True, "config_mismatch": True}),
    ("service_health", {"healthy": False, "status_code": 500}),
])
def test_flags_other_scopes_or_generic_distress_are_not_a_local_effect(kind, payload):
    assert locals_for(output([rec(kind,"s",payload)])) == set()


@pytest.mark.parametrize("state", ["MISSING", "UNAVAILABLE"])
def test_unavailable_latest_same_mechanism_is_a_barrier_not_a_negative(state):
    a = rec(PG, "s", DIRECT[0][1], stamp=-2)
    b = rec(PG, "s", {}, state=state)
    for order in permutations([a,b]):
        assert locals_for(output(order)) == set()


def test_tied_disagreement_identity_collision_and_future_delivery_do_not_certify():
    a = rec(PG, "s", DIRECT[0][1], eid="a")
    counter = rec(PG, "s", {"reachable": True,"contended": False,"lock_waiting_queries": 0}, eid="b")
    for order in permutations([a,counter]):
        assert locals_for(output(order)) == set()
    other = rec(RQ, "another", DIRECT[1][1], eid="a")
    assert locals_for(output([a,other])) == set()
    future = rec(PG, "s", DIRECT[0][1], stamp=1)
    assert locals_for(output([future])) == set()


def test_separate_scopes_and_duplicate_invariance():
    a = rec(PG, "local", DIRECT[0][1], eid="first")
    b = rec(RQ, "remote", DIRECT[1][1], eid="second")
    expected = partial(output([a,b]))
    assert locals_for(output([a,b])) == {("local","database_contention"),("remote","resource_pressure")}
    assert partial(output([b,a,a,b])) == expected
    assert expected["root_set_status"] != "COMPLETE"
