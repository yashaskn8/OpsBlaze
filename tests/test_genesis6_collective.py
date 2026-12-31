"""Native triage must preserve evidence beyond the first page of ranked assets."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.agentic_contracts import AgentOutput
from backend.agentic_defense import AgenticDefenseControlPlane
from backend.collaborative_intelligence import EvidenceGraph, GraphEvidenceBinding
from backend.security_ingest import SecurityEventV2

NOW = datetime(2026, 12, 29, tzinfo=UTC)


def event(index, *, kind="metric", action="saturation", outcome="failure", observed=NOW):
    return SecurityEventV2(
        version=2, tenant="panel", asset=f"svc-{index:03}", source=kind,
        event_id=f"{action}-{index}", kind=kind, action=action,
        outcome=outcome, observed=observed, severity=8 if kind == "endpoint" else None,
    )


def investigate(events, *, extended=False):
    result = AgenticDefenseControlPlane().investigate(
        tenant="panel", events=events, until=NOW, include_extended_agents=extended,
        freshness_report={"checked": True},
    )
    assert not result["effect_authorized"] and not result["promotion_eligible"]
    assert not result["collective_review"]["independence_proven"]
    return result


@pytest.mark.parametrize("extended", [False, True])
def test_every_admitted_failure_reaches_collective_and_independent_review(extended):
    rows = [event(i) for i in range(32)]
    controls = [rows[0], event(32, outcome="success"), event(33, observed=NOW + timedelta(seconds=1))]
    result = investigate(controls + rows[::-1], extended=extended)
    review = result["collective_review"]
    assert review["status"] == "completed"
    assert {a["asset"]: a["outcome"] for a in review["assets"]} == {
        row.asset: "operational_anomaly" for row in rows
    }
    for asset in review["assets"]:
        assert asset["operational_records"] == 1 and asset["suspicious_records"] == 0
    verification = result["independent_verification"]
    assert verification["verified_citation_count"] == len(rows)
    assert not verification["invalid_citations"] and not verification["investigation_rejected"]


def test_lower_ranked_conflict_retains_distinct_operational_and_endpoint_records():
    rows = [
        row for i in range(21)
        for row in (
            event(i),
            event(i, kind="endpoint", action="file_integrity"),
            event(i, kind="endpoint", action="process_anomaly"),
        )
    ]
    result = investigate(rows)
    assets = result["collective_review"]["assets"]
    assert len(assets) == 21
    for asset in assets:
        assert asset["outcome"] == "contradicted"
        assert asset["operational_records"] == 1 and asset["suspicious_records"] == 2


@pytest.mark.parametrize("count", [257, 2000])
def test_admitted_fleet_scales_to_the_default_event_budget(count):
    result = investigate([event(i) for i in reversed(range(count))])
    review = result["collective_review"]
    assert review["status"] == "completed"
    assert len(review["assets"]) == review["references_examined"] == count
    for item in review["assets"]:
        assert item["outcome"] == "operational_anomaly"
        record, = item["evidence"]
        assert record["reference"] == f"event:metric:saturation-{int(item['asset'][4:])}"
    check = result["independent_verification"]
    assert check["verified_citation_count"] == count
    assert not check["invalid_citations"] and not check["investigation_rejected"]


def test_excess_assets_are_explicitly_incomplete_without_a_favorable_prefix():
    graph = EvidenceGraph(tenant="panel", investigation_id="capacity")
    bindings = [GraphEvidenceBinding(str(i), str(i), f"svc-{i}", "metric", NOW, "src")
                for i in range(2001)]
    graph.bind_primary_evidence(bindings)
    for binding in bindings:
        graph.add_node(node_id=f"claim-{binding.reference}", kind="agent_finding",
                       source_agent="metric", asset=binding.asset, category="operational_failure",
                       data={"citations": [binding.reference]})
    review = graph.review_assets(cutoff=NOW, role_statuses={"metric": "completed"}, freshness_status="FRESH")
    assert review["status"] == "bounded_incomplete" and review["assets"] == []


@pytest.mark.parametrize("assets", [255, 256, 257])
def test_distinct_measurements_also_scale_on_smaller_fleets(assets):
    rows = [event(i).model_copy(update={"asset": f"app-{i % assets}"}) for i in range(1800)]
    result = investigate(rows)
    review = result["collective_review"]
    assert review["status"] == "completed"
    assert len(review["assets"]) == assets
    assert sum(a["operational_records"] for a in review["assets"]) == len(rows)
    assert not result["independent_verification"]["invalid_citations"]


def test_indexed_challenges_respect_revisions_and_do_not_cross_assets():
    graph = EvidenceGraph(tenant="panel", investigation_id="revision")

    def submit(role, **records):
        graph.ingest_agent_output(AgentOutput(
            tenant="panel", investigation_id="revision", agent_id=role,
            confidence=.5, execution_status="completed", audit_id="audit",
            duration_ms=0., recommended_next_step="Review findings", **records,
        ))

    submit("early", counterevidence=({"asset": "svc"}, {"asset": "other"}))
    graph.revise_node(prior_node_id="ce:early:svc:0", new_node_id="challenge",
                      source_agent="early", updated_data={"asset": "svc"}, reason="updated")
    submit("reader", observations=({"asset": "svc"},), hypotheses=({"asset": "other"},))
    graph.revise_node(prior_node_id="obs:reader:svc:0", new_node_id="claim",
                      source_agent="reader", updated_data={"asset": "svc"}, reason="updated")
    submit("late", counterevidence=({"asset": "svc"},))
    links = {(e["source"], e["target"]) for e in graph.edges if e["relation"] == "contradicts"}
    assert ("challenge", "obs:reader:svc:0") in links
    assert ("challenge", "claim") in links and ("ce:late:svc:0", "claim") in links
    assert ("ce:early:other:1", "hyp:reader:0") in links
    assert ("ce:early:svc:0", "obs:reader:svc:0") not in links
    assert all(graph.nodes[src]["asset"] == graph.nodes[dst]["asset"] for src, dst in links)
