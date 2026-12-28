"""Defensive contract checks using only inert, in-process data."""

from datetime import UTC, datetime, timedelta

import pytest

import backend.agentic_defense as control
from backend.agentic_contracts import AgentOutput, HandoffReplayGuard
from backend.collaborative_intelligence import (
    EvidenceGraph,
    run_independent_verification,
)
from backend.security_ingest import SecurityEventV2
from backend.supply_chain_intel import ServiceAccountRecord

NOW = datetime(2026, 4, 15, 12, tzinfo=UTC)


def run(**kwargs):
    return control.AgenticDefenseControlPlane().investigate_omega_x(
        tenant="test-a", investigation_id="inv-test", events=[], until=NOW, **kwargs
    )


def account(tenant):
    return ServiceAccountRecord(
        tenant=tenant,
        principal_hash="abc",
        asset="test",
        role_scope="read_only",
        mfa_enforced=True,
        key_age_days=0,
    )


def output(**changes):
    values = {
        "agent_id": "network_intelligence",
        "tenant": "test-a",
        "investigation_id": "inv-test",
        "confidence": 0.2,
        "recommended_next_step": "Inspect",
        "execution_status": "abstained",
        "audit_id": "audit-test",
        "duration_ms": 0,
    }
    return AgentOutput(**{**values, **changes})


def test_auxiliary_record_budget_applies_before_agents_execute():
    with pytest.raises(control.AgentBudgetExceeded, match="event count"):
        run(
            service_accounts=[account("test-a")],
            budget=control.ExecutionBudget(max_events=0),
        )


def test_auxiliary_input_tenant_is_checked_before_dispatch():
    with pytest.raises(control.AgentTrustViolation, match="cross-tenant"):
        run(service_accounts=[account("test-b")])


def test_graph_rejects_different_investigation_before_adding_nodes():
    graph = EvidenceGraph(tenant="test-a", investigation_id="inv-other")
    with pytest.raises(PermissionError, match="cross-investigation"):
        graph.ingest_agent_output(output(input_evidence_refs=("event:monitor:1",)))
    assert graph.nodes == {}


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant", "test-b"),
        ("investigation_id", "inv-other"),
        ("agent_id", "alert_triage"),
        ("audit_id", "wrong-audit"),
        ("execution_status", "scheduled"),
    ],
)
def test_returned_contract_must_match_invocation(monkeypatch, field, value):
    original = control.analyze_network_domain

    def mismatched(**kwargs):
        payload, record = original(**kwargs)
        return payload, record.model_copy(update={field: value})

    monkeypatch.setattr(control, "analyze_network_domain", mismatched)
    with pytest.raises(control.AgentTrustViolation, match="invocation"):
        run()


def test_same_tenant_different_investigation_and_role_do_not_pass_verification():
    result, _ = run_independent_verification(
        tenant="test-a",
        investigation_id="inv-test",
        authoritative_evidence_refs=set(),
        agent_outputs={"alert_triage": output(investigation_id="inv-other")},
        recommendations=[],
        handoffs=[],
        handoff_verify_key=b"",
        replay_guard=HandoffReplayGuard(),
        adversarial_report={},
        audit_chain_valid=True,
    )
    assert result["verdict"] == "REJECTED"
    assert set(result["rejection_reasons"]) >= {
        "investigation_attribution_mismatch:alert_triage",
        "role_attribution_mismatch:alert_triage",
    }
    assert result["citation_coverage_measured"] is False


def test_failed_role_cannot_be_named_as_a_completed_handoff_sender():
    result = run(fault_inject_agent="alert_triage")
    assert (
        result["execution_accounting"]["per_agent"]["alert_triage"]["status"]
        == "failed"
    )
    assert all(
        h["sender_agent"] != "alert_triage" for h in result["authenticated_handoffs"]
    )


def test_cancelled_result_never_published_to_downstream(monkeypatch):
    budget = control.ExecutionBudget()
    original = control.validate_telemetry_integrity

    def stop(**kwargs):
        value = original(**kwargs)
        budget.cancelled = True
        return value

    monkeypatch.setattr(control, "validate_telemetry_integrity", stop)
    with pytest.raises(control.AgentSuspendedError, match="cancelled"):
        run(budget=budget)


@pytest.mark.parametrize(
    "report,expected",
    [
        ({}, "UNKNOWN"),
        ({"checked": "false"}, "UNKNOWN"),
        ({"checked": 1}, "UNKNOWN"),
        ({"checked": True, "missing_or_stale_sources": []}, "FRESH"),
        ({"missing_or_stale_sources": ["system"]}, "IMPAIRED"),
    ],
)
def test_freshness_is_never_inferred_from_a_truthy_nonboolean(report, expected):
    assert (
        run(freshness_report=report)["telemetry_integrity"]["freshness_status"]
        == expected
    )


def test_isolated_failure_does_not_publish_arbitrary_handler_details(monkeypatch):
    def failed(**kwargs):
        raise RuntimeError("arbitrary private diagnostic details")

    monkeypatch.setattr(control, "analyze_network_domain", failed)
    trail = control.AgentAuditTrail()
    result = run(audit_trail=trail)
    rec = result["execution_accounting"]["per_agent"]["network_intelligence"]
    assert rec["status"] == "failed" and rec["reason"] == "RuntimeError"
    assert "arbitrary private diagnostic" not in str(trail.entries)
    assert result["execution_accounting"]["per_agent"]["identity_intelligence"][
        "started_at"
    ]


def test_integrity_audits_raw_but_siblings_and_verifier_only_receive_admitted_events():
    event = SecurityEventV2(
        version=2,
        tenant="test-a",
        source="monitor",
        event_id="one",
        asset="system",
        kind="metric",
        action="saturation",
        outcome="failure",
        observed=NOW,
    )
    stable = event.model_copy(update={"event_id": "stable"})
    rows = [
        stable,
        stable,
        event,
        event.model_copy(update={"outcome": "success"}),
        event.model_copy(update={"observed": NOW + timedelta(seconds=1)}),
        event.model_copy(update={"source": "retired"}),
        event.model_copy(update={"source": "unknown"}),
    ]
    got = control.AgenticDefenseControlPlane().investigate_omega_x(
        tenant="test-a",
        events=rows,
        until=NOW,
        enrolled_sources={"monitor", "retired"},
        revoked_sources={"retired"},
    )
    assert got["telemetry_integrity"]["primary_event_admission"] == {
        "received": 7,
        "admitted": 1,
        "duplicate": 1,
        "conflicting": 2,
        "future": 1,
        "untrusted_source": 2,
    }
    assert got["agent_outputs"]["independent_verification"]["input_evidence_refs"] == (
        "event:monitor:stable",
    )
    assert got["effect_authorized"] is False


@pytest.mark.parametrize(
    "target,refs,citation,approved",
    [
        ("original", ("event:monitor:one",), "event:monitor:one", True),
        ("different", ("event:monitor:one",), "event:monitor:one", False),
        ("original", ("event:monitor:one",), "signal:observation", True),
        ("different", ("event:monitor:one",), "signal:observation", False),
        ("original", ("event:monitor:unknown",), "signal:observation", False),
    ],
)
def test_non_authorizing_recommendation_requires_target_bound_support(
    target, refs, citation, approved
):
    domain = output(
        agent_id="network_intelligence",
        execution_status="completed",
        observations=(
            {"asset": "original", "signals": ("observation",), "citations": refs},
        ),
    )
    rec = {
        "recommendation_id": "rec-test",
        "action_type": "network_mitigation_review",
        "target_asset": target,
        "evidence_citations": [citation],
        "effect_authorized": False,
        "requires_independent_approval": True,
    }
    v, _ = run_independent_verification(
        tenant="test-a",
        investigation_id="inv-test",
        authoritative_evidence_refs={"event:monitor:one"},
        agent_outputs={"network_intelligence": domain},
        recommendations=[rec],
        handoffs=[],
        handoff_verify_key=b"",
        replay_guard=HandoffReplayGuard(),
        adversarial_report={},
        audit_chain_valid=True,
    )
    assert (not v["investigation_rejected"]) == approved
    assert v["effect_authorized"] is False


@pytest.mark.parametrize(
    "action,target,citations,ok",
    [
        ("undefined_action", "system", ["event:monitor:one"], False),
        (None, None, ["event:monitor:one"], False),
        ("monitor_and_escalate", None, ["event:monitor:one"], True),
        ("monitor", None, ["event:monitor:one"], True),
        ("monitor", None, ["event:monitor:absent"], False),
        ("monitor", "system", ["event:monitor:one"], True),
        ("monitor", "different", ["event:monitor:one"], False),
        ("monitor_and_escalate", "different", ["event:monitor:one"], False),
        ("monitor_and_escalate", "system", ["event:monitor:one"], True),
        (
            "monitoring_continuity_restoration",
            "retired",
            ["stale_source:retired"],
            True,
        ),
        (
            "monitoring_continuity_restoration",
            "different,retired",
            ["stale_source:retired"],
            False,
        ),
    ],
)
def test_informational_action_has_explicit_scope(action, target, citations, ok):
    domain = output(
        agent_id="network_intelligence",
        execution_status="completed",
        observations=({"asset": "system", "citations": ["event:monitor:one"]},),
    )
    result, _ = run_independent_verification(
        tenant="test-a",
        investigation_id="inv-test",
        authoritative_evidence_refs={"event:monitor:one", "stale_source:retired"},
        agent_outputs={"network_intelligence": domain},
        recommendations=[
            {
                "action_type": action,
                "target_asset": target,
                "evidence_citations": citations,
                "effect_authorized": False,
                "requires_independent_approval": True,
            }
        ],
        handoffs=[],
        handoff_verify_key=b"",
        replay_guard=HandoffReplayGuard(),
        adversarial_report={},
        audit_chain_valid=True,
    )
    assert (not result["investigation_rejected"]) == ok
    assert result["effect_authorized"] is False
