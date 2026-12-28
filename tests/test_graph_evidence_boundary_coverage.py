"""Review bounds and provenance controls; no empirical detector accuracy inference."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.agentic_contracts import AgentOutput
from backend.collaborative_intelligence import (
    EvidenceGraph,
    GraphEvidenceBinding,
    _role_window,
    run_adversarial_verification,
)
from backend.security_ingest import SecurityEventV2

NOW=datetime(2026,4,2,tzinfo=UTC)
ROLE="network_intelligence"


def graph(bindings=()):
    g=EvidenceGraph(tenant="t",investigation_id="inv-lab")
    g.bind_primary_evidence(list(bindings))
    return g


def finding(g,key,asset="svc",refs=("good",),role=ROLE,category="operational_failure",data=None):
    g.add_node(node_id=key,kind="agent_finding",source_agent=role,asset=asset,category=category,
               data={"citations":list(refs)} if data is None else data)


def review(g):
    return g.review_assets(cutoff=NOW,role_statuses={ROLE:"completed","alert_triage":"completed"},
                           freshness_status="FRESH")


def test_unknown_or_naive_binding_time_excluded_without_losing_valid_corroboration():
    g=graph([GraphEvidenceBinding("good","g","svc","network",NOW,"src"),
             GraphEvidenceBinding("naive","n","svc","network",NOW.replace(tzinfo=None),"src"),
             GraphEvidenceBinding("missing","m","svc","network",None,"src"),
             GraphEvidenceBinding("noexporter","u","svc","network",NOW,None)])
    finding(g,"a",refs=("good","naive","missing","noexporter"))
    assert {r.record_id for r in g._node_refs(g.nodes["a"],cutoff=NOW)}=={"g","u"}
    item=review(g)["assets"][0]
    assert item["outcome"]=="review_required"
    assert item["operational_records"]==2
    assert item["gaps"]=={"unknown_observation_time":2,"unknown_upstream_source":1}
    assert not item["effect_authorized"]


def test_bounded_asset_and_reference_review_never_returns_partial_positive_roster():
    g=graph([GraphEvidenceBinding("good","g","svc","network",NOW,"src")])
    for i in range(257):
        finding(g,f"f{i}",asset=f"svc-{i}")
    result=review(g)
    assert result["status"]=="bounded_incomplete" and result["assets"]==[]
    g=graph([GraphEvidenceBinding("good","g","a","network",NOW,"src"),
             GraphEvidenceBinding("bref","b","b","network",NOW,"src")])
    finding(g,"first",asset="a")
    for i in range(101):
        finding(g,f"p{i}",asset="b",refs=["bref"]*100)
    result=review(g)
    assert result["status"]=="bounded_incomplete" and not result["assets"]
    assert 9900<=result["references_examined"]<=10000


def test_per_claim_budget_and_unscoped_mixed_claim_cannot_supply_a_positive_result():
    g=graph([GraphEvidenceBinding("good","g","svc","network",NOW,"src")])
    finding(g,"large",refs=["good"]*101)
    item=review(g)["assets"][0]
    assert item["outcome"]=="insufficient_evidence" and item["gaps"]["citation_budget_exceeded"]==1
    g=graph([GraphEvidenceBinding("good","g","svc","network",NOW,"src")])
    finding(g,"legacy",role="alert_triage",data={"conflict_preserved":True,"citations":["good"]})
    item=review(g)["assets"][0]
    assert item["outcome"]=="review_required" and item["operational_records"]==0
    assert item["gaps"]["missing_category_citations"]==1


def test_graph_mutations_preserve_role_scope_and_node_identity():
    g=graph()
    finding(g,"a")
    with pytest.raises(KeyError):
        g.add_edge(source="missing",target="a",relation="supports",agent=ROLE)
    g.add_edge(source="a",target="a",relation="supports",agent=ROLE)
    assert not g.edges
    finding(g,"b")
    g.add_edge(source="a",target="b",relation="supports",agent=ROLE)
    g.add_edge(source="a",target="b",relation="supports",agent=ROLE)
    assert len(g.edges)==1
    with pytest.raises(KeyError):
        g.revise_node(prior_node_id="missing",new_node_id="c",source_agent=ROLE,updated_data={},reason="unknown")


def test_analytical_window_requires_aware_cutoff_and_unambiguous_wire_citations():
    def e(source,eid):
        return SecurityEventV2(version=2,tenant="t",source=source,event_id=eid,asset="svc",
                               kind="metric",observed=NOW,action="degradation",outcome="failure")
    with pytest.raises(ValueError,match="timezone"):
        _role_window([e("src","1")],"t",NOW.replace(tzinfo=None),timedelta(minutes=5))
    with pytest.raises(ValueError,match="ambiguous"):
        _role_window([e("src:x","a"),e("src","x:a")],"t",NOW,timedelta(minutes=5))
    assert not _role_window([e("src","1")],"t",NOW,timedelta(minutes=5),include_end=False)


def test_adversarial_review_rejects_foreign_output_before_reasoning():
    o=AgentOutput(tenant="foreign",investigation_id="inv-lab",agent_id=ROLE,audit_id="audit",
                  input_evidence_refs=(),observations=(),hypotheses=(),counterevidence=(),
                  confidence=.8,duration_ms=1.,execution_status="completed",recommended_next_step="Review")
    with pytest.raises(PermissionError,match="foreign analytical"):
        run_adversarial_verification(tenant="t",investigation_id="inv-lab",agent_outputs={ROLE:o},evidence_graph=graph(),
                                     telemetry_integrity={},recommendations=[])
