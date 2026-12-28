"""Targeted regression tests closing Phase D surviving mutants and boundary edge cases."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.adapters.simulator import Permit, permit_digest
from backend.effects.gateway import EffectConflict, prepare_receipt
from backend.models import EffectReceipt, Incident, IncidentPlan, SimulatorTarget
from backend.probes.gateway import (
    FRESHNESS_WINDOW,
    PROBE_CATALOG,
    classify_evidence_freshness,
    invoke_probe,
    issue_incident_capabilities,
    list_incident_capabilities,
)
from backend.schemas import IncidentCreate
from backend.services import VersionConflict, admit_incident, request_cancellation


def test_mutant_18_probe_catalog_health_cap_enforced_at_two():
    assert PROBE_CATALOG["simulator.health"]["max_calls_per_incident"] == 2


@pytest.mark.asyncio
async def test_mutant_18_third_simulator_health_probe_denied(sessions_fixture):
    async with sessions_fixture() as s:
        s.add(SimulatorTarget(tenant_id="t-m18", target_id="svc-m18", version=1, healthy=False))
        await s.commit()
        inc = await admit_incident(s, "t-m18", "k-m18", IncidentCreate(target_id="svc-m18"))
        inc_id = inc.id
        inc2 = await admit_incident(s, "t-m18", "k-m18-2", IncidentCreate(target_id="svc-m18"))
        inc2_id = inc2.id
    await issue_incident_capabilities(sessions_fixture, "t-m18", inc_id)
    first = await invoke_probe(sessions_fixture, "t-m18", inc_id, 1, "simulator.health")
    second = await invoke_probe(sessions_fixture, "t-m18", inc_id, 2, "simulator.health")
    third = await invoke_probe(sessions_fixture, "t-m18", inc_id, 3, "simulator.health")
    assert first.outcome == "OK"
    assert second.outcome == "OK"
    assert third.outcome == "DENIED"

    await invoke_probe(sessions_fixture, "t-m18", inc2_id, 1, "simulator.health")
    async with sessions_fixture() as s:
        caps = await list_incident_capabilities(s, "t-m18", inc2_id)
    assert caps is not None
    health_cap = next(c for c in caps if c["catalog_id"] == "simulator.health")
    assert health_cap["max_calls"] <= 3


def test_mutant_20_freshness_window_strict_five_minute_boundary():
    assert FRESHNESS_WINDOW == timedelta(minutes=5)
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    fresh = SimpleNamespace(validity="VALID", expires_at=now + timedelta(hours=1), observed_at=now - timedelta(seconds=299))
    edge = SimpleNamespace(validity="VALID", expires_at=now + timedelta(hours=1), observed_at=now - timedelta(seconds=300))
    stale = SimpleNamespace(validity="VALID", expires_at=now + timedelta(hours=1), observed_at=now - timedelta(seconds=301))
    assert classify_evidence_freshness(fresh, now=now) == "FRESH"
    assert classify_evidence_freshness(edge, now=now) == "FRESH"
    assert classify_evidence_freshness(stale, now=now) == "STALE"


@pytest.mark.asyncio
async def test_mutant_23_receipt_expected_version_mismatch_rejected(sessions_fixture):
    plan_id = uuid4()
    async with sessions_fixture() as s:
        inc = await admit_incident(s, "t-m23", "k-m23", IncidentCreate(target_id="svc-m23"))
        inc_id = inc.id
        s.add(IncidentPlan(
            id=plan_id,
            tenant_id="t-m23",
            incident_id=inc_id,
            action_id="SIMULATOR_MARK_HEALTHY",
            target_id="svc-m23",
            expected_version=1,
            plan_digest="a" * 64,
            evidence_ids=[],
            status="APPROVED",
            version=2,
            review_epoch=1,
        ))
        await s.commit()

    permit = Permit(
        tenant_id="t-m23",
        target_id="svc-m23",
        incident_id=inc_id,
        action_digest="a" * 64,
        fence=1,
        expected_version=1,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    effect_id = await prepare_receipt(sessions_fixture, permit)
    # Tamper receipt.expected_version directly while keeping permit_digest untouched.
    async with sessions_fixture() as s:
        row = await s.scalar(select(EffectReceipt).where(EffectReceipt.id == effect_id))
        assert row is not None
        assert row.permit_digest == permit_digest(permit)
        row.expected_version = 99
        await s.commit()

    with pytest.raises(EffectConflict, match="reused"):
        await prepare_receipt(sessions_fixture, permit)


@pytest.mark.asyncio
async def test_mutant_06_cancel_version_conflict_rejected(sessions_fixture):
    async with sessions_fixture() as s:
        inc = await admit_incident(s, "t-m06", "k-m06", IncidentCreate(target_id="svc-m06"))
        inc_id = inc.id
        with pytest.raises(VersionConflict):
            await request_cancellation(s, "t-m06", inc_id, expected_version=999)
        refreshed = await s.get(Incident, inc_id)
        assert refreshed.status_projection == "DISPATCH_PENDING"


@pytest.mark.asyncio
async def test_step5_additional_domain_mutants_killed(sessions_fixture):
    from sqlalchemy import update

    from backend import kubernetes_inventory, operational_governance
    from backend.evaluation import ml_triage
    from backend.incident_coordination import (
        CoordinationConflict,
        CoordinationEdit,
        edit_coordination,
    )
    from backend.investigator.baseline import inspect
    from backend.models import ApprovalGrant
    from backend.plans import (
        PlanConflict,
        current_plan_evidence_is_intact,
        digest_plan,
        revoke_approval,
    )

    # #72 ml_triage cross-split family must raise specific message even with >=2 families/classes
    def _row(cid, fam, split, exp):
        return {
            "case_id": cid, "family": fam, "split": split, "expected": exp,
            "features": {
                "target_available": True, "unresolved_effects_on_target": 0,
                "disputed_outcomes_on_target": 0, "probe_limit": 2, "source_freshness": "FRESH",
            },
        }

    cross_rows = [
        _row("1", "f1", "train", "PROPOSE"), _row("2", "f2", "train", "ABSTAIN"),
        _row("3", "f3", "validation", "PROPOSE"), _row("4", "f4", "validation", "ABSTAIN"),
        _row("5", "f5", "test", "PROPOSE"), _row("6", "f1", "test", "ABSTAIN"),
    ]
    with pytest.raises(ValueError, match="scenario family crosses splits"):
        ml_triage.partition(cross_rows)

    # #74 kubernetes_inventory available == desired -> AVAILABLE
    k8s = kubernetes_inventory.normalize({
        "kind": "DeploymentList", "apiVersion": "apps/v1",
        "metadata": {"resourceVersion": "1"},
        "items": [{"metadata": {"name": "api", "namespace": "prod", "generation": 2},
                   "spec": {"replicas": 3},
                   "status": {"availableReplicas": 3, "observedGeneration": 2}}],
    }, "prod")
    assert k8s["deployments"][0]["state"] == "AVAILABLE"

    # #78 operational_governance.audit_page bounds check
    async with sessions_fixture() as s:
        with pytest.raises(ValueError, match="invalid audit bounds"):
            await operational_governance.audit_page(s, "t-gov", "events", "24h", 51)
        with pytest.raises(ValueError, match="invalid audit bounds"):
            await operational_governance.audit_page(s, "t-gov", "bad", "24h", 10)

    # #65 target.healthy / #67 plan_digest / #68 revoke_approval on REJECTED grant / #80 closed incident coordination
    async with sessions_fixture() as s:
        s.add(SimulatorTarget(tenant_id="t-p5", target_id="svc-p5", version=1, healthy=False))
        await s.commit()
        inc = await admit_incident(s, "t-p5", "k-p5", IncidentCreate(target_id="svc-p5"))
        inc_id = inc.id
        inc_closed = await admit_incident(s, "t-p5", "k-p5-closed", IncidentCreate(target_id="svc-p5"))
        closed_id = inc_closed.id
        await s.execute(update(Incident).where(Incident.id == closed_id).values(status_projection="VERIFIED"))
        await s.commit()

    # #80 closed incident coordination rejected
    edit = CoordinationEdit(severity="SEV2", owner_team="core", ack_target_minutes=15, resolve_target_minutes=60, acknowledge=False)
    async with sessions_fixture() as s:
        with pytest.raises(CoordinationConflict, match="read-only"):
            await edit_coordination(s, "t-p5", closed_id, "op-1", 0, edit)

    await inspect(sessions_fixture, "t-p5", inc_id, allow_memory=False)
    async with sessions_fixture() as s:
        plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc_id))
        assert plan is not None
        assert await current_plan_evidence_is_intact(s, plan) is True
        # #67 tampered digest must fail intactness
        orig_digest = plan.plan_digest
        plan.plan_digest = "0" * 64
        assert await current_plan_evidence_is_intact(s, plan) is False
        plan.plan_digest = orig_digest
        # #65 if target becomes healthy, plan evidence must no longer be intact
        await s.execute(update(SimulatorTarget).where(SimulatorTarget.tenant_id == "t-p5", SimulatorTarget.target_id == "svc-p5").values(healthy=True))
        await s.commit()
        assert await current_plan_evidence_is_intact(s, plan) is False

    # #68 revoke_approval rejects REJECTED grant even with matching grant.version
    grant_id = uuid4()
    plan2_id = uuid4()
    async with sessions_fixture() as s:
        inc2 = await admit_incident(s, "t-p5", "k-p5-rej", IncidentCreate(target_id="svc-p5"))
        await s.flush()
        s.add(IncidentPlan(
            id=plan2_id, tenant_id="t-p5", incident_id=inc2.id,
            action_id="SIMULATOR_MARK_HEALTHY", target_id="svc-p5",
            expected_version=1, plan_digest=digest_plan("t-p5", inc2.id, "svc-p5", 1, []),
            evidence_ids=[], status="REJECTED", version=2, review_epoch=1,
        ))
        await s.flush()
        s.add(ApprovalGrant(
            id=grant_id, tenant_id="t-p5", plan_id=plan2_id,
            plan_digest="b" * 64, reviewer_id="rev-1",
            scope="SIMULATOR_MARK_HEALTHY", decision="REJECT", state="REJECTED",
            reason="rejected plan", version=1, expires_at=datetime.now(UTC) + timedelta(minutes=5),
        ))
        await s.commit()
    async with sessions_fixture() as s:
        with pytest.raises(PlanConflict, match="consumed, revoked or version"):
            await revoke_approval(s, "t-p5", grant_id, expected_version=1, reviewer_identity="rev-2", reason="attempt revoke rejected grant")

