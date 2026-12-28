"""Network topology can establish fan-out, not use of AI by an intruder."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.agentic_defense import AgenticDefenseControlPlane
from backend.security_analytics import analyze
from backend.security_infra_data import analyze_network_domain
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin

NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
TENANT = "fanout-scope"


def rows(n):
    return [
        SecurityEventV2(version=2, tenant=TENANT, source="network", asset="app",
                        event_id=f"row-{i}", observed=NOW - timedelta(seconds=30),
                        kind="network", action="flow", outcome="success", peer=f"peer-{i}",
                        bytes_sent=20_000_000, connections=15)
        for i in range(n)
    ]


def topology(approved=0):
    edges = {("app", f"peer-{i}") for i in range(approved)}
    return {"edges": sorted(edges), "expected_pin": graph_pin(TENANT, edges)}


def domain(events, graph):
    result, out = analyze_network_domain(
        tenant=TENANT, investigation_id="investigate-fanout", until=NOW,
        events=events, graph=graph,
    )
    assert result["effect_authorized"] is False and out.effect_authorized is False
    return result["signals"], out


def legacy(events, graph):
    result = analyze(events, tenant=TENANT, until=NOW, graph=graph)
    assert result["promotion_eligible"] is False
    return result["reports"]


@pytest.mark.parametrize("n", [4, 6])
def test_fanout_reports_topology_and_limits_without_attributing_ai(n):
    report, out = domain(rows(n), topology())
    old = legacy(rows(n), topology())
    for item in [*report, *old, *out.observations, *out.hypotheses]:
        assert item["category"] == "suspicious_observation"
        assert "unexpected_service_communication" in item["signals"]
        assert "unapproved_peer_fanout" in item["signals"]
        assert "ai_assisted_intrusion_pattern" not in item["signals"]
        assert item["ai_attribution"] == "not_established"
    assert "peer_fanout_does_not_establish_ai_involvement" in out.confidence_limitations


@pytest.mark.parametrize("n,approved,graph_available", [(3, 0, True), (6, 4, True), (6, 6, True), (6, 0, False)])
def test_topology_and_threshold_not_weakened(n, approved, graph_available):
    events = rows(n)
    graph = topology(approved) if graph_available else None
    report, out = domain(events, graph)
    old = legacy(events, graph)
    for item in [*report, *old, *out.observations, *out.hypotheses]:
        assert "unapproved_peer_fanout" not in item["signals"]
        assert "ai_assisted_intrusion_pattern" not in item["signals"]
        assert "ai_attribution" not in item
        assert ("unexpected_service_communication" in item["signals"]) == (graph_available and approved < n)


def test_integrated_read_only_review_retained_with_primary_citations():
    result = AgenticDefenseControlPlane().investigate_omega_x(
        tenant=TENANT, investigation_id="investigate-integrated-fanout", until=NOW,
        events=rows(4), graph=topology(), freshness_report={"checked": True},
    )
    network, = result["network_intelligence"]
    assert "unapproved_peer_fanout" in network["signals"]
    assert network["ai_attribution"] == "not_established"
    assert "ai_assisted_intrusion_pattern" not in network["signals"]
    reviews = [r for r in result["recommendations"] if r["action_type"] == "network_mitigation_review"]
    review, = reviews
    assert set(review["evidence_citations"]) == {f"event:network:row-{i}" for i in range(4)}
    assert review["effect_authorized"] is False and review["requires_independent_approval"] is True
    assert result["effect_authorized"] is False
    assert result["independent_verification"]["verdict"] in ("APPROVED", "APPROVED_WITH_WARNINGS")
