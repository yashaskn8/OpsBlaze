"""Primary-reference and collaborative attribution contracts, not field metrics."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.agentic_contracts import AgentOutput, HandoffReplayGuard
from backend.collaborative_intelligence import (
    EvidenceGraph,
    GraphEvidenceBinding,
    correlate_cross_domain_incidents,
    run_independent_verification,
)
from backend.omega_xii_security_and_stats import (
    run_evidence_graph_qualification,
    run_expanded_14case_verification_stress,
)

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def output(role, *, asset="a", citations=(), category="suspicious_observation", hypotheses=(), counter=()):
    return AgentOutput(tenant="scope", investigation_id="inv-bound", agent_id=role, audit_id="audit-bound",
                       input_evidence_refs=tuple(citations), observations=({"asset": asset, "category": category,
                                                                           "citations": list(citations)},),
                       hypotheses=tuple(hypotheses), counterevidence=tuple(counter),
                       confidence=0.8, duration_ms=1., execution_status="completed",
                       recommended_next_step="Review admitted facts")


def graph(bindings):
    g = EvidenceGraph(tenant="scope", investigation_id="inv-bound")
    g.bind_primary_evidence(bindings)
    return g


def test_agent_outputs_never_manufacture_primary_evidence_or_promote_live_boolean():
    g = graph([
        GraphEvidenceBinding("event:s:1", "record-one", "a", "identity", NOW),
        GraphEvidenceBinding("alias-one", "record-one", "a", "identity", NOW),
        GraphEvidenceBinding("event:s:2", "record-two", "b", "network", NOW),
        GraphEvidenceBinding("event:s:3", "record-three", "a", "metric", NOW),
    ])
    first = output("identity_intelligence", citations=("event:s:1", "made-up", "event:s:2"))
    g.ingest_agent_output(first)
    g.ingest_agent_output(output("network_intelligence", citations=("alias-one",)))
    g.ingest_agent_output(output("telemetry_integrity", citations=("event:s:3",), category="benign"))
    assert "made-up" not in g.nodes
    assert not any(e["source"] == "event:s:2" and e["relation"] == "supports" for e in g.edges)
    row = g.count_independent_evidence("a")
    assert row["unique_independent_evidence_count"] == 2
    assert row["duplicate_citation_mentions_collapsed"] == 1
    assert row["unresolved_or_not_asset_bound_mentions"] == 2
    out = g.determine_asset_outcome("a", independent_human_confirmation=True)
    assert out["outcome"] == "suspicious_security_observation"
    assert not out["human_confirmation_simulated"]
    # A genuinely distinct suspicious record increases support, never the authority.
    g.ingest_agent_output(output("endpoint_intelligence", citations=("event:s:3",)))
    assert g.determine_asset_outcome("a", independent_human_confirmation=True)["outcome"] == "supported"


def test_ambiguous_aliases_quarantined_and_node_collisions_or_cyclic_revisions_rejected():
    g = graph([GraphEvidenceBinding("same", "a", "a", "api", NOW),
               GraphEvidenceBinding("same", "b", "b", "api", NOW)])
    assert g.primary_bindings() == {}
    assert g.to_dict()["ambiguous_primary_reference_count"] == 1
    with pytest.raises(ValueError, match="immutable"):
        g.bind_primary_evidence([])
    o = output("identity_intelligence", citations=("same",),
               hypotheses=({"hypothesis_id": "obs:identity_intelligence:a:0", "asset": "a"},))
    g.ingest_agent_output(o)
    assert g.nodes["obs:identity_intelligence:a:0"]["kind"] == "agent_finding"
    assert g.nodes["hyp:identity_intelligence:0"]["kind"] == "hypothesis"
    assert "same" not in g.nodes
    assert g.determine_asset_outcome("a")["outcome"] == "insufficient_evidence"
    with pytest.raises(ValueError, match="identity already assigned"):
        g.add_node(node_id="hyp:identity_intelligence:0", kind="hypothesis", source_agent="another")
    with pytest.raises(ValueError, match="new identity"):
        g.revise_node(prior_node_id="hyp:identity_intelligence:0", new_node_id="hyp:identity_intelligence:0",
                      source_agent="another", updated_data={}, reason="invalid")


def test_counterevidence_edges_and_nested_data_preserved_under_ingestion_order():
    a = output("identity_intelligence", citations=("ref",))
    b = output("network_intelligence", counter=({"asset": "a", "detail": "approved change", "citations": ["ref"]},))
    bindings = [GraphEvidenceBinding("ref", "r", "a", "identity", NOW)]
    one, two = graph(bindings), graph(bindings)
    one.ingest_agent_output(a)
    one.ingest_agent_output(b)
    two.ingest_agent_output(b)
    two.ingest_agent_output(a)
    # Graph contains the same relations even when counterevidence arrives first.
    def relations(g):
        return {(e["source"], e["target"], e["relation"]) for e in g.edges}
    assert relations(one) == relations(two)
    a.observations[0]["citations"].append("later-mutation")
    assert one.nodes["obs:identity_intelligence:a:0"]["data"]["citations"] == ["ref"]
    published = one.to_dict()
    for node in published["nodes"]:
        if node["node_id"] == "obs:identity_intelligence:a:0":
            node["data"]["citations"].clear()
    assert one.nodes["obs:identity_intelligence:a:0"]["data"]["citations"] == ["ref"]


def test_correlation_requires_current_asset_bound_observation_and_counts_underlying_records():
    g = graph([
        GraphEvidenceBinding("api:s:old", "old", "a", "api", NOW - timedelta(minutes=6)),
        GraphEvidenceBinding("api:s:now", "now", "a", "api", NOW - timedelta(minutes=1)),
        GraphEvidenceBinding("alias-now", "now", "a", "api", NOW - timedelta(minutes=1)),
    ])
    g.ingest_agent_output(output("identity_intelligence", asset="a", citations=("api:s:old",)))
    g.ingest_agent_output(output("network_intelligence", asset="b", citations=("api:s:now",)))
    g.ingest_agent_output(output("endpoint_intelligence", asset="c", citations=("invented",)))
    kwargs = {"tenant": "scope", "investigation_id": "inv-bound", "events": [], "graph": None, "evidence_graph": g, "until": NOW}
    report, _ = correlate_cross_domain_incidents(**kwargs)
    assert report["incident_count"] == 0
    g.ingest_agent_output(output("application_api_security", citations=("api:s:now",)))
    g.ingest_agent_output(output("cloud_security", citations=("alias-now",)))
    result, _ = correlate_cross_domain_incidents(**kwargs)
    incident, = result["incidents"]
    assert incident["assets"] == ["a"]
    assert incident["independent_observation_count"] == incident["raw_alert_count"] == 1
    assert incident["kinds"] == ["api"]
    assert incident["confidence"] == 0.55
    assert incident["corroborating_domains"] == ["application_api_security", "cloud_security"]
    assert "single_observed_modality" in incident["uncertainty"]


@pytest.mark.parametrize("actual_owner, expected", [("a", True), ("b", False)])
def test_actual_verifier_rechecks_owner_despite_agent_assertion(actual_owner, expected):
    ref = "event:s:1"
    result, _ = run_independent_verification(
        tenant="scope", investigation_id="inv-bound", authoritative_evidence_refs={ref},
        authoritative_bindings={ref: GraphEvidenceBinding(ref, "primary", actual_owner, "identity", NOW)},
        agent_outputs={"identity_intelligence": output("identity_intelligence", citations=(ref,))},
        recommendations=[{"recommendation_id":"rec-bound", "target_asset":"a",
                          "action_type":"identity_session_review_and_revocation",
                          "evidence_citations":[ref], "effect_authorized":False,
                          "requires_independent_approval":True}],
        handoffs=[], handoff_verify_key=b"", replay_guard=HandoffReplayGuard(),
        adversarial_report={}, audit_chain_valid=True)
    assert (not result["investigation_rejected"]) == expected
    assert not result["effect_authorized"]


def test_legacy_seven_state_simulation_explicit_and_independent_stress_remain_valid():
    report = run_evidence_graph_qualification()
    assert report["all_seven_outcomes_verified"] and report["confirmation_fixture_simulated_only"]
    assert run_expanded_14case_verification_stress()["passed_stress_cases"] == 14
