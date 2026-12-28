"""Contract controls; not an efficacy dataset."""
from datetime import UTC, datetime

import pytest

from backend.collaborative_intelligence import EvidenceGraph, GraphEvidenceBinding

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
ROLE = "alert_triage"


def graph():
    g = EvidenceGraph(tenant="t", investigation_id="inv")
    g.bind_primary_evidence(
        [GraphEvidenceBinding("a", "a", "svc", "log", NOW, "logs"),
         GraphEvidenceBinding("b", "b", "svc", "metric", NOW, "metrics")]
    )
    return g


def add(g, name, kind, category, refs):
    g.add_node(node_id=name,kind=kind,source_agent=ROLE,asset="svc",category=category,
               data={"citations":refs})


def review(g):
    return g.review_assets(cutoff=NOW, role_statuses={ROLE:"completed"},
                           freshness_status="FRESH")["assets"][0]


@pytest.mark.parametrize("category", ["operational_failure","suspicious_observation"])
def test_hypothesis_is_not_a_category_finding_even_if_it_cites_an_exact_record(category):
    g=graph()
    add(g,"possible","hypothesis",category,["a"])
    item=review(g)
    assert item["outcome"]=="review_required"
    assert item["operational_records"]==item["suspicious_records"]==0
    assert item["hypothesis_only_records"]==1
    assert item["evidence"][0]["hypothesis_roles"]==[ROLE]
    assert item["evidence"][0]["finding_roles"]==[]
    assert not item["effect_authorized"]


def test_extra_hypothetical_record_does_not_inflate_existing_category():
    g=graph()
    add(g,"finding","agent_finding","operational_failure",["a"])
    add(g,"possible","hypothesis","operational_failure",["a","b"])
    item=review(g)
    assert item["outcome"]=="operational_anomaly"
    assert item["operational_records"]==1
    assert item["hypothesis_only_records"]==1
    assert item["evidence"][0]["finding_roles"]==[ROLE]


def test_opposing_hypothesis_preserved_but_not_claimed_as_observed_conflict():
    g=graph()
    add(g,"finding","agent_finding","operational_failure",["a"])
    add(g,"possible","hypothesis","suspicious_observation",["b"])
    item=review(g)
    assert item["outcome"]=="review_required"
    assert item["operational_records"]==1
    assert item["suspicious_records"]==0
    assert item["hypothesis_only_records"]==1
    assert not item["effect_authorized"]
