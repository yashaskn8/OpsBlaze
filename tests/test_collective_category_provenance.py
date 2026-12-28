"""Controlled regressions for verified graph/triage boundary defects, not accuracy cases."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.agentic_defense import AgenticDefenseControlPlane
from backend.collaborative_intelligence import (
    EvidenceGraph,
    GraphEvidenceBinding,
    run_adversarial_verification,
)
from backend.evaluation.banking_reference_env import (
    BANKING_ASSET_CRITICALITY,
    banking_pinned_graph,
    build_banking_qualification_fixtures,
)
from backend.security_infra_data import triage_alerts_independently
from backend.security_ingest import SecurityEventV2

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
TENANT = "bank-sandbox-tenant"


def event(source, eid, kind, observed=NOW):
    return SecurityEventV2(
        version=2,
        tenant=TENANT,
        source=source,
        event_id=eid,
        asset="svc",
        kind=kind,
        action="saturation",
        outcome="failure",
        observed=observed,
    )


def test_mixed_triage_preserves_category_specific_primary_support_and_identity():
    op = event("metric-source", "op", "metric")
    _, output = triage_alerts_independently(
        tenant=TENANT,
        investigation_id="inv-check",
        events=[op],
        domain_findings={
            "identity_intelligence": [
                {
                    "asset": "svc",
                    "category": "suspicious_observation",
                    "signals": ["review"],
                    "citations": ["event:idp:auth"],
                }
            ]
        },
    )
    g = EvidenceGraph(tenant=TENANT, investigation_id="inv-check")
    g.bind_primary_evidence(
        [
            GraphEvidenceBinding(
                "event:metric-source:op", "op", "svc", "metric", NOW, "metric-source"
            ),
            GraphEvidenceBinding(
                "event:idp:auth", "auth", "svc", "identity", NOW, "idp"
            ),
        ]
    )
    g.ingest_agent_output(output)
    obs = next(
        n
        for n in g.nodes.values()
        if n["kind"] == "agent_finding" and n["category"] == "suspicious_observation"
    )
    assert {b.record_id for b in g._node_refs(obs)} == {"auth"}
    report = g.review_assets(
        cutoff=NOW,
        role_statuses={"alert_triage": "completed"},
        freshness_status="FRESH",
    )
    item = report["assets"][0]
    assert item["outcome"] == "contradicted"
    assert (item["suspicious_records"], item["operational_records"]) == (1, 1)
    assert item["citing_roles"] == [
        "alert_triage"
    ]  # no artificial extra agent for a mixed queue
    assert item["distinct_source_ids"] == ["idp", "metric-source"]
    assert not report["independence_proven"] and not item["effect_authorized"]
    assert {x["observed_at"] for x in item["evidence"]} == {NOW.isoformat()}


def test_ambiguous_old_wrong_asset_and_duplicate_aliases_do_not_become_independent_votes():
    g = EvidenceGraph(tenant=TENANT, investigation_id="inv-check")
    g.bind_primary_evidence(
        [
            GraphEvidenceBinding("a", "same", "svc", "identity", NOW, "idp"),
            GraphEvidenceBinding("alias", "same", "svc", "identity", NOW, "idp"),
            GraphEvidenceBinding(
                "stale",
                "different",
                "svc",
                "identity",
                NOW - timedelta(minutes=6),
                "idp",
            ),
            GraphEvidenceBinding("other", "o", "elsewhere", "identity", NOW, "idp"),
        ]
    )
    for role, refs in (
        ("identity_intelligence", ["a", "alias", "stale", "other", "lost"]),
        ("network_intelligence", ["alias"]),
    ):
        g.add_node(
            node_id=role,
            kind="agent_finding",
            source_agent=role,
            asset="svc",
            category="suspicious_observation",
            data={"citations": refs},
        )
    result = g.review_assets(
        cutoff=NOW,
        role_statuses={
            "identity_intelligence": "completed",
            "network_intelligence": "completed",
        },
        freshness_status="FRESH",
    )
    item = result["assets"][0]
    assert item["suspicious_records"] == 1
    assert item["distinct_source_ids"] == ["idp"]
    assert item["outcome"] == "review_required"
    assert item["gaps"] == {
        "outside_review_window": 1,
        "unresolved_or_ambiguous_reference": 1,
        "wrong_or_unbound_asset": 1,
    }
    assert result["assets"][0]["evidence"][0]["citing_roles"] == [
        "identity_intelligence",
        "network_intelligence",
    ]


def test_revision_cannot_amend_other_role_or_admitted_evidence_and_relinks_new_citations():
    g = EvidenceGraph(tenant=TENANT, investigation_id="inv-check")
    g.bind_primary_evidence(
        [GraphEvidenceBinding("a", "a", "svc", "identity", NOW, "idp")]
    )
    g.add_node(
        node_id="h",
        kind="hypothesis",
        source_agent="identity_intelligence",
        asset="svc",
    )
    with pytest.raises(PermissionError):
        g.revise_node(
            prior_node_id="h",
            new_node_id="tamper",
            source_agent="network_intelligence",
            updated_data={},
            reason="not owner",
        )
    g.revise_node(
        prior_node_id="h",
        new_node_id="new",
        source_agent="identity_intelligence",
        updated_data={"category": "suspicious_observation", "citations": ["a"]},
        reason="new interpretation",
    )
    assert g.nodes["h"]["superseded_by"] == "new"
    assert any(
        e["source"] == "a" and e["target"] == "new" and e["relation"] == "supports"
        for e in g.edges
    )
    with pytest.raises(PermissionError):
        g.revise_node(
            prior_node_id="a",
            new_node_id="fake",
            source_agent="admitted_input",
            updated_data={},
            reason="primary evidence is immutable",
        )


def test_same_input_secondary_review_is_bounded_and_missing_not_healthy():
    g = EvidenceGraph(tenant=TENANT, investigation_id="inv-check")
    g.add_node(
        node_id="x",
        kind="agent_finding",
        source_agent="network_intelligence",
        asset="svc",
        category="suspicious_observation",
        data={"citations": ["missing"]},
    )
    item = g.review_assets(
        cutoff=NOW,
        freshness_status="UNKNOWN",
        role_statuses={
            "network_intelligence": "failed",
            "endpoint_intelligence": "skipped",
        },
    )
    assert item["assets"][0]["outcome"] == "unknown"
    assert item["unavailable_roles"] == {
        "network_intelligence": "failed",
        "endpoint_intelligence": "skipped",
    }
    with pytest.raises(RuntimeError, match="cancelled"):

        def stop():
            raise RuntimeError("cancelled")

        g.review_assets(
            cutoff=NOW, freshness_status="FRESH", role_statuses={}, check_active=stop
        )
    for i in range(2048):
        g.add_node(
            node_id=f"extra{i}",
            kind="agent_finding",
            source_agent="network_intelligence",
            asset="svc",
        )
    bounded = g.review_assets(cutoff=NOW, freshness_status="FRESH", role_statuses={})
    assert bounded["status"] == "bounded_incomplete" and not bounded["assets"]
    assert not g.to_dict()["node_projection_complete"]


def test_adversarial_review_rejects_foreign_graph_before_using_any_claims():
    g = EvidenceGraph(tenant="foreign", investigation_id="inv-check")
    with pytest.raises((ValueError, PermissionError)):
        run_adversarial_verification(
            tenant=TENANT,
            investigation_id="inv-check",
            agent_outputs={},
            evidence_graph=g,
            telemetry_integrity={},
            recommendations=[],
        )


def test_existing_bank_monitoring_disruption_uses_real_freshness_and_allows_continuity_only():
    f = next(
        x
        for x in build_banking_qualification_fixtures(tenant=TENANT, until=NOW)
        if x.scenario_id == "bank-09-monitoring-disruption"
    )
    inputs = {
        "tenant": TENANT,
        "events": f.events,
        "until": NOW,
        "graph": banking_pinned_graph(TENANT),
        "freshness_report": f.freshness_report,
        "api_observations": f.api_observations,
        "financial_transactions": f.financial_transactions,
        "data_observations": f.data_observations,
        "cloud_configs": f.cloud_configs,
        "service_accounts": f.service_accounts,
        "asset_criticality": BANKING_ASSET_CRITICALITY,
    }
    for extended in (False, True):
        result = AgenticDefenseControlPlane().investigate(
            **inputs, include_extended_agents=extended
        )
        profile = result["investigation_profile"]
        review = result["collective_review"]
        assert len(profile["selected_roles"]) == (19 if extended else 12)
        assert len(profile["omitted_roles"]) == (0 if extended else 7)
        assert review["freshness_status"] == "IMPAIRED"
        assert result["abstention"]["abstained"]
        assert (
            "telemetry_freshness_degraded:IMPAIRED"
            in result["independent_verification"]["warnings"]
        )
        assert not result["independent_verification"]["investigation_rejected"]
        assert all(a["outcome"] == "unknown" for a in review["assets"])
        assert result["effect_authorized"] is False


def test_existing_operational_outage_causal_hypothesis_is_not_promoted_to_security():
    f = next(
        x
        for x in build_banking_qualification_fixtures(tenant=TENANT, until=NOW)
        if x.scenario_id == "bank-11-operational-dependency-outage"
    )
    result = AgenticDefenseControlPlane().investigate_omega_x(
        tenant=TENANT,
        events=f.events,
        until=NOW,
        graph=banking_pinned_graph(TENANT),
        freshness_report=f.freshness_report,
        api_observations=f.api_observations,
        financial_transactions=f.financial_transactions,
        data_observations=f.data_observations,
        cloud_configs=f.cloud_configs,
        service_accounts=f.service_accounts,
        asset_criticality=BANKING_ASSET_CRITICALITY,
    )
    assert result["triage"]["category_counts"] == {"operational_failure": 3}
    rca_hypotheses = [
        n
        for n in result["evidence_graph"]["nodes"]
        if n["kind"] == "hypothesis" and n["source_agent"] == "rca_investigation"
    ]
    assert rca_hypotheses and all(
        n["category"] == "unclassified_hypothesis" for n in rca_hypotheses
    )
    assert not result["evidence_graph"]["disagreements"]
    ledger = next(
        a
        for a in result["collective_review"]["assets"]
        if a["asset"] == "core-ledger-db"
    )
    assert ledger["suspicious_records"] == 0 and ledger["operational_records"] >= 1
    assert ledger["outcome"] == "operational_anomaly"
    assert result["effect_authorized"] is False


def test_total_review_citation_cap_discards_partial_projection():
    g = EvidenceGraph(tenant=TENANT, investigation_id="inv-check")
    for i in range(101):
        g.add_node(
            node_id=str(i),
            kind="agent_finding",
            source_agent="network_intelligence",
            asset=f"asset{i}",
            category="suspicious_observation",
            data={"citations": [f"missing:{j}" for j in range(100)]},
        )
    result = g.review_assets(
        cutoff=NOW,
        freshness_status="FRESH",
        role_statuses={"network_intelligence": "completed"},
    )
    assert result["status"] == "bounded_incomplete" and result["assets"] == []
    assert result["references_examined"] == 10_000


def test_window_boundary_never_turns_same_identity_into_independent_observations():
    a = event("metric-source", "same", "metric")
    b = event("metric-source", "conflict", "metric")
    changed = b.model_copy(update={"outcome": "success"})
    result = AgenticDefenseControlPlane().investigate_stream_windows(
        tenant=TENANT,
        events=[a, b, a, changed],
        until=NOW,
        window_size=1,
        include_extended_agents=False,
        freshness_report={"checked": True, "missing_or_stale_sources": []},
    )
    assert result["stream_admission"] == {
        "received": 4,
        "admitted": 1,
        "future": 0,
        "untrusted_source": 0,
        "duplicate": 1,
        "conflicting": 2,
    }
    assert (
        result["total_events_received"] == 4 and result["total_events_processed"] == 1
    )
    assert result["windows_processed"] == 1 and result["window_profile"] == "core_12"
    assert result["windows"][0]["agents_invoked"] == 12
    result = AgenticDefenseControlPlane().investigate_stream_windows(
        tenant=TENANT,
        events=[b, changed],
        until=NOW,
        window_size=1,
    )
    assert result["stream_state"] == "no_admitted_observations"
    assert result["windows_processed"] == 0 and not result["effect_authorized"]


def test_foreign_stream_event_fails_preflight_before_any_prefix_is_processed(
    monkeypatch,
):
    from backend.agentic_defense import AgentTrustViolation

    a = event("source", "a", "metric")
    b = a.model_copy(update={"tenant": "foreign", "event_id": "b"})
    plane = AgenticDefenseControlPlane()

    def unexpected(**kwargs):
        pytest.fail(
            "no tenant prefix may execute before complete stream scope validation"
        )

    monkeypatch.setattr(plane, "investigate", unexpected)
    with pytest.raises(AgentTrustViolation, match="cross-tenant stream"):
        plane.investigate_stream_windows(
            tenant=TENANT, events=[a, b], until=NOW, window_size=1
        )
