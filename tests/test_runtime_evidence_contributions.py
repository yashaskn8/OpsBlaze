from datetime import UTC, datetime, timedelta

import pytest

from backend.collaborative_intelligence import (
    EvidenceGraph,
    correlate_cross_domain_incidents,
    forecast_observable_escalation,
    investigate_root_cause,
)
from backend.security_ingest import SecurityEventV2

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CASE = {"tenant": "lab", "investigation_id": "case-test", "until": NOW}


def metric(i, *, asset="db", source="metrics", delta=60, tenant="lab"):
    return SecurityEventV2(version=2, tenant=tenant, asset=asset, source=source, event_id=str(i),
                           kind="metric", observed=NOW - timedelta(seconds=delta),
                           action="degradation", outcome="failure", error_rate=0.8)


def graph():
    return EvidenceGraph(tenant=CASE["tenant"], investigation_id=CASE["investigation_id"])


def node(g, name, cites, asset="db"):
    g.add_node(node_id=name, kind="agent_finding", source_agent=name, asset=asset,
               category="operational_failure", data={"citations": cites})


def test_four_role_opinions_do_not_become_four_independent_modalities():
    g = graph()
    fresh, stale, future, other = metric("fresh"), metric("stale", delta=999), metric("future", delta=-1), metric("peer", asset="peer")
    for name in ["triage", "rca", "network", "integrity"]:
        node(g, name, ["event:metrics:fresh", "event:metrics:future", "event:metrics:stale", "event:metrics:peer"])
    log = SecurityEventV2(version=2, tenant="lab", asset="db", source="logs", event_id="L", kind="log",
                          observed=fresh.observed, action="error", outcome="failure")
    events = [fresh, stale, future, other, log]
    report, out = investigate_root_cause(**CASE, events=events, graph=None, evidence_graph=g)
    assert report["ranked"][0]["support"] == 1
    assert report["ranked"][0]["citations"] == ["event:metrics:fresh"]
    assert report["abstained"] and out.execution_status == "abstained"
    assert set(out.input_evidence_refs) == {"event:metrics:fresh", "event:metrics:peer", "event:logs:L"}
    node(g, "logs", [["logs", "L"]])
    report, _ = investigate_root_cause(**CASE, events=events, graph=None, evidence_graph=g)
    assert report["ranked"][0]["support"] == 2 and report["ranked"][0]["observed"] == ["log", "metric"]


@pytest.mark.parametrize("invoke", [investigate_root_cause, correlate_cross_domain_incidents])
def test_role_graph_scope_and_time_checked_and_refs_bounded_after_sorting(invoke):
    good = [metric(i) for i in range(120)]
    kwargs = dict(**CASE, graph=None, evidence_graph=graph())
    _, a = invoke(**kwargs, events=good)
    _, b = invoke(**kwargs, events=list(reversed(good)) + [metric("later", delta=-1)])
    assert a.input_evidence_refs == b.input_evidence_refs
    assert len(a.input_evidence_refs) == 100
    with pytest.raises(ValueError, match="cross-tenant"):
        invoke(**kwargs, events=[metric(1, tenant="other")])
    kwargs["evidence_graph"] = EvidenceGraph(tenant="lab", investigation_id="unrelated-case")
    with pytest.raises(PermissionError, match="scope"):
        invoke(**kwargs, events=good)


def test_predictive_redelivery_is_idempotent_and_conflicting_or_ambiguous_refs_rejected():
    unique = [metric(i, delta=i * 300 + 1) for i in range(48)]
    a, _ = forecast_observable_escalation(**CASE, events=unique)
    b, _ = forecast_observable_escalation(**CASE, events=unique * 3)
    assert a == b and a["db:metrics"]["failures"]["horizons"]["300s"]["estimate"] == 1.
    with pytest.raises(ValueError, match="conflicting"):
        forecast_observable_escalation(**CASE, events=[unique[0], unique[0].model_copy(update={"outcome": "success"})])
    with pytest.raises(ValueError, match="ambiguous"):
        forecast_observable_escalation(**CASE, events=[metric("b:c", source="a"), metric("c", source="a:b")])


def test_orchestrator_retains_only_unambiguous_references_before_dispatch():
    from backend.agentic_defense import _admit_observations
    a, b = metric("b:c", source="a"), metric("c", source="a:b")
    early, late = metric("early", delta=30), metric("late", delta=15)
    events = [late, b, a, early, a, early]
    kwargs = {"until": NOW, "enrolled": None, "revoked": None}
    expected = ([early, late], {"received": 6, "admitted": 2, "future": 0,
                                "untrusted_source": 0, "duplicate": 1, "conflicting": 3})
    assert _admit_observations(events, **kwargs) == expected
    assert _admit_observations(list(reversed(events)), **kwargs) == expected
    assert _admit_observations([a], **kwargs)[0] == [a]  # colons alone are valid
