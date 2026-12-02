
from datetime import UTC

import pytest
from sqlalchemy import select, update

from backend.adapters.conformance import execute_suite
from backend.investigator.baseline import inspect
from backend.models import (
    EffectReceipt,
    Evidence,
    Incident,
    IncidentPlan,
    OutboxEntry,
    ProbeCall,
    ResourceEpoch,
    SimulatorTarget,
)
from backend.plans import PlanConflict, decide_plan, execute_approved_simulator_plan
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.fixture
async def proposed_lab(sessions_fixture):
    async with sessions_fixture() as session:
        async with session.begin():
            session.add(SimulatorTarget(tenant_id="a", target_id="checkout", version=3, healthy=False, last_fence=0))
            session.add(ResourceEpoch(tenant_id="a", target_id="checkout", latest_fence=0, version_seen=3))
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "a", "plan-key", IncidentCreate(target_id="checkout"))
    assert await inspect(sessions_fixture, "a", incident.id) == "SIMULATOR_REVIEW_REQUIRED"
    async with sessions_fixture() as session:
        async with session.begin():
            await session.execute(
                update(Incident)
                .where(Incident.id == incident.id)
                .values(status_projection="AWAITING_APPROVAL", status_version=2)
            )
        plan = await session.scalar(select(IncidentPlan))
        plan_id = plan.id
    return sessions_fixture, incident.id, plan_id


@pytest.mark.asyncio
async def test_approval_is_version_bound_and_simulator_only(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        with pytest.raises(PlanConflict):
            await decide_plan(session, "a", plan_id, 10, "APPROVE")
    async with sessions() as session:
        plan = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        assert plan.status == "APPROVED"
    assert await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id) == "NEEDS_REVIEW"
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    assert await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id) == "VERIFIED"
    assert await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id) == "VERIFIED"
    async with sessions() as session:
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert target.healthy and target.version == 4
        intents = list((await session.scalars(select(OutboxEntry))).all())
        assert [row.kind for row in intents] == [
            "START_WORKFLOW", "PLAN_DECIDED", "PROJECT_EXPERIENCE",
        ]


@pytest.mark.asyncio
async def test_rejection_cannot_trigger_effect(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        await decide_plan(session, "a", plan_id, 1, "REJECT")
    assert await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id) == "NEEDS_REVIEW"
    async with sessions() as session:
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert not target.healthy


@pytest.mark.asyncio
async def test_wrong_tenant_and_stale_target_rejected(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        assert await decide_plan(session, "b", plan_id, 1, "APPROVE") is None
    async with sessions() as session:
        async with session.begin():
            target = await session.get(SimulatorTarget, ("a", "checkout"))
            target.version = 9
    async with sessions() as session:
        with pytest.raises(PlanConflict):
            await decide_plan(session, "a", plan_id, 1, "APPROVE")


@pytest.mark.asyncio
async def test_approved_plan_does_not_execute_after_evidence_is_tampered(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        plan = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        evidence_id = plan.evidence_ids[0]
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    async with sessions() as session:
        async with session.begin():
            from uuid import UUID
            row = await session.get(Evidence, UUID(evidence_id))
            row.redacted_excerpt = '{"healthy":true}'
    assert await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id) == "NEEDS_REVIEW"
    async with sessions() as session:
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert target.healthy is False and target.version == 3
        assert (await session.scalars(select(EffectReceipt))).all() == []


async def test_approved_plan_does_not_dispatch_after_evidence_retention_deadline(proposed_lab):
    from datetime import UTC, datetime, timedelta
    from uuid import UUID

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        plan = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        evidence_id = UUID(plan.evidence_ids[0])
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    async with sessions.begin() as session:
        evidence = await session.get(Evidence, evidence_id)
        assert evidence.validity == "VALID"
        evidence.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id) == "NEEDS_REVIEW"
    async with sessions() as session:
        assert await session.scalar(select(EffectReceipt.id).where(EffectReceipt.incident_id == incident_id)) is None
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert (target.version, target.healthy) == (3, False)


@pytest.mark.asyncio
async def test_approval_rejects_modified_plan_digest(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        async with session.begin():
            plan = await session.get(IncidentPlan, plan_id)
            plan.plan_digest = "0" * 64
    async with sessions() as session:
        with pytest.raises(PlanConflict):
            await decide_plan(session, "a", plan_id, 1, "APPROVE")


@pytest.mark.asyncio
async def test_healthy_target_blocks_approval_without_version_change(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        async with session.begin():
            target = await session.get(SimulatorTarget, ("a", "checkout"))
            target.healthy = True
    async with sessions() as session:
        with pytest.raises(PlanConflict, match="evidence"):
            await decide_plan(session, "a", plan_id, 1, "APPROVE")


@pytest.mark.asyncio
async def test_rehashed_but_semantically_false_evidence_cannot_trigger_effect(proposed_lab):
    import hashlib
    from uuid import UUID

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        plan = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        evidence_id = plan.evidence_ids[0]
    async with sessions() as session:
        async with session.begin():
            row = await session.get(Evidence, UUID(evidence_id))
            row.redacted_excerpt = '{"healthy":true}'
            row.sha256 = hashlib.sha256(row.redacted_excerpt.encode()).hexdigest()
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    assert (
        await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id)
        == "NEEDS_REVIEW"
    )
    async with sessions() as session:
        assert (await session.scalars(select(EffectReceipt))).all() == []
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert target.healthy is False and target.version == 3


@pytest.mark.asyncio
async def test_reviewer_policy_epoch_revocation_blocks_new_effect(proposed_lab, monkeypatch):
    from backend.settings import Settings

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        approved = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        assert approved.review_epoch == 1
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    monkeypatch.setattr(
        "backend.plans.get_settings",
        lambda: Settings(review_epoch=2),
    )
    assert (
        await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id)
        == "NEEDS_REVIEW"
    )
    async with sessions() as session:
        assert (await session.scalars(select(EffectReceipt))).all() == []
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert target.healthy is False


@pytest.mark.asyncio
async def test_incident_creator_cannot_approve_own_plan(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    actor = "oidc:synthetic-subject-identifier"
    async with sessions() as session:
        async with session.begin():
            incident = await session.get(Incident, incident_id)
            incident.created_by = actor
    async with sessions() as session:
        with pytest.raises(PlanConflict, match="creator"):
            await decide_plan(
                session, "a", plan_id, 1, "APPROVE", decided_by=actor,
            )
    async with sessions() as session:
        plan = await session.get(IncidentPlan, plan_id)
        assert plan.status == "PROPOSED" and plan.version == 1


@pytest.mark.asyncio
async def test_approval_grant_consumed_by_first_effect_send(proposed_lab):
    from backend.models import ApprovalGrant
    from backend.plans import revoke_approval

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        approved = await decide_plan(
            session, "a", plan_id, 1, "APPROVE",
            decided_by="DEV_REVIEWER_CREDENTIAL",
            reason="checked simulator evidence and target version",
        )
        assert approved.status == "APPROVED"

    async with sessions() as session:
        grant = await session.scalar(
            select(ApprovalGrant).where(ApprovalGrant.plan_id == plan_id)
        )
        grant_id = grant.id
        assert grant.plan_digest == approved.plan_digest
        assert grant.scope == "SIMULATOR_MARK_HEALTHY"
        assert grant.state == "APPROVED" and grant.version == 1

    assert (await execute_suite(sessions)).state == "LAB_PASS"
    assert await execute_approved_simulator_plan(
        sessions, "a", incident_id, plan_id
    ) == "VERIFIED"

    async with sessions() as session:
        consumed = await session.get(ApprovalGrant, grant_id)
        assert consumed.state == "CONSUMED"
        assert consumed.consumed_at is not None
        assert consumed.version == 2
    async with sessions() as session:
        with pytest.raises(PlanConflict, match="consumed"):
            await revoke_approval(
                session, "a", grant_id, 2,
                "DEV_REVIEWER_CREDENTIAL",
                "attempt to revoke completed simulator action",
            )


@pytest.mark.asyncio
async def test_approval_revoked_before_dispatch_blocks_new_effect(proposed_lab):
    from backend.models import ApprovalGrant, ApprovalRevocation
    from backend.plans import revoke_approval

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        await decide_plan(session, "a", plan_id, 1, "APPROVE")
    async with sessions() as session:
        grant = await session.scalar(
            select(ApprovalGrant).where(ApprovalGrant.plan_id == plan_id)
        )
        grant_id = grant.id
    async with sessions() as session:
        revoked = await revoke_approval(
            session, "a", grant_id, 1, "DEV_REVIEWER_CREDENTIAL",
            "review approval withdrawn before dispatch",
        )
        assert revoked.state == "REVOKED"
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    assert await execute_approved_simulator_plan(
        sessions, "a", incident_id, plan_id
    ) == "NEEDS_REVIEW"
    async with sessions() as session:
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert target.healthy is False and target.version == 3
        assert (await session.scalars(select(EffectReceipt))).all() == []
        audit = await session.scalar(
            select(ApprovalRevocation).where(
                ApprovalRevocation.approval_id == grant_id
            )
        )
        assert audit.revoked_by == "DEV_REVIEWER_CREDENTIAL"
        assert (await session.get(IncidentPlan, plan_id)).status == "REVOKED"


@pytest.mark.asyncio
async def test_expired_grant_never_starts_a_new_effect(proposed_lab):
    from datetime import datetime, timedelta

    from backend.models import ApprovalGrant

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        await decide_plan(session, "a", plan_id, 1, "APPROVE")
    async with sessions() as session:
        async with session.begin():
            grant = await session.scalar(select(ApprovalGrant))
            grant.expires_at = datetime.now(UTC) - timedelta(seconds=5)
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    assert await execute_approved_simulator_plan(
        sessions, "a", incident_id, plan_id
    ) == "NEEDS_REVIEW"
    async with sessions() as session:
        assert (await session.scalars(select(EffectReceipt))).all() == []


@pytest.mark.asyncio
async def test_oidc_reviewer_rejects_legacy_incident_without_creator(proposed_lab):
    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        incident = await session.get(Incident, incident_id)
        assert incident.created_by is None
    async with sessions() as session:
        with pytest.raises(PlanConflict, match="authenticated creator"):
            await decide_plan(
                session, "a", plan_id, 1, "APPROVE",
                decided_by="oidc:" + "e" * 32,
            )
    async with sessions() as session:
        plan = await session.get(IncidentPlan, plan_id)
        assert plan.status == "PROPOSED"


@pytest.mark.asyncio
async def test_approved_plan_rechecks_original_probe_evidence_links(proposed_lab):
    from uuid import UUID

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        plan = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        second_evidence = UUID(plan.evidence_ids[1])
    assert (await execute_suite(sessions)).state == "LAB_PASS"

    async with sessions() as session:
        async with session.begin():
            first_probe = await session.scalar(
                select(ProbeCall).where(
                    ProbeCall.incident_id == incident_id,
                    ProbeCall.step_no == 1,
                )
            )
            first_probe.evidence_id = second_evidence

    assert (
        await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id)
        == "NEEDS_REVIEW"
    )
    async with sessions() as session:
        assert (await session.scalars(select(EffectReceipt))).all() == []
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert not target.healthy and target.version == 3


@pytest.mark.asyncio
async def test_forbidden_probe_after_approval_blocks_new_effect(proposed_lab):
    from backend.probes.gateway import invoke_probe

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        approved = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        assert approved.status == "APPROVED"
    assert (await execute_suite(sessions)).state == "LAB_PASS"

    denied = await invoke_probe(
        sessions, "a", incident_id, 3, "shell.exec"
    )
    assert denied.outcome == "DENIED"
    assert await execute_approved_simulator_plan(
        sessions, "a", incident_id, plan_id
    ) == "NEEDS_REVIEW"

    async with sessions() as session:
        assert (await session.scalars(select(EffectReceipt))).all() == []
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert not target.healthy and target.version == 3


@pytest.mark.asyncio
async def test_redteam_revoked_creator_cannot_dispatch_preapproved_effect(proposed_lab):
    from backend.security.revocation import revoke_identity

    sessions, incident_id, plan_id = proposed_lab
    creator = "oidc:" + "a" * 32
    reviewer = "oidc:" + "b" * 32
    admin = "oidc:" + "c" * 32

    async with sessions() as session:
        async with session.begin():
            incident = await session.get(Incident, incident_id)
            incident.created_by = creator
    async with sessions() as session:
        plan = await decide_plan(
            session, "a", plan_id, 1, "APPROVE", decided_by=reviewer,
        )
        assert plan.status == "APPROVED"

    async with sessions() as session:
        revoked, count = await revoke_identity(
            session, "a", creator, admin,
            "incident creator was revoked after approval",
        )
        assert revoked.actor_id == creator
        assert count == 0
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    assert await execute_approved_simulator_plan(
        sessions, "a", incident_id, plan_id
    ) == "NEEDS_REVIEW"
    async with sessions() as session:
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert target.version == 3 and not target.healthy
        assert (await session.scalars(select(EffectReceipt))).all() == []


@pytest.mark.asyncio
async def test_redteam_revoked_creator_cannot_receive_new_approval(proposed_lab):
    from backend.security.revocation import revoke_identity

    sessions, incident_id, plan_id = proposed_lab
    creator = "oidc:" + "d" * 32
    reviewer = "oidc:" + "e" * 32
    admin = "oidc:" + "f" * 32
    async with sessions() as session:
        async with session.begin():
            incident = await session.get(Incident, incident_id)
            incident.created_by = creator
    async with sessions() as session:
        await revoke_identity(
            session, "a", creator, admin,
            "incident origin identity access withdrawn",
        )
    async with sessions() as session:
        with pytest.raises(PlanConflict, match="evidence"):
            await decide_plan(
                session, "a", plan_id, 1, "APPROVE", decided_by=reviewer,
            )
    async with sessions() as session:
        plan = await session.get(IncidentPlan, plan_id)
        assert plan.status == "PROPOSED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tamper", ["adapter", "target", "version", "digest", "plan_action"],
)
async def test_redteam_receipt_plan_substitution_never_crosses_sent(
    proposed_lab, tamper,
):
    from uuid import uuid4

    from backend.effects.gateway import EffectConflict, set_state
    from backend.models import ApprovalGrant

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        approved = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        digest = approved.plan_digest
        expected_version = approved.expected_version

    receipt_id = uuid4()
    async with sessions() as session:
        async with session.begin():
            session.add(EffectReceipt(
                id=receipt_id, tenant_id="a", incident_id=incident_id,
                plan_digest="0" * 64 if tamper == "digest" else digest,
                target_id="other-target" if tamper == "target" else "checkout",
                adapter_id="external" if tamper == "adapter" else "simulator",
                idempotency_key=str(receipt_id), fence=1,
                expected_version=expected_version + (1 if tamper == "version" else 0),
                state="PREPARED", attempt_count=0,
            ))
            if tamper == "plan_action":
                plan = await session.get(IncidentPlan, plan_id)
                plan.action_id = "UNAUTHORIZED_ACTION"

    with pytest.raises(EffectConflict):
        await set_state(sessions, receipt_id, "SENT", plan_id=plan_id)
    async with sessions() as session:
        receipt = await session.get(EffectReceipt, receipt_id)
        approval = await session.scalar(
            select(ApprovalGrant).where(ApprovalGrant.plan_id == plan_id)
        )
        assert receipt.state == "PREPARED"
        assert receipt.attempt_count == 0
        assert approval.state == "APPROVED"


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("source_version", "untrusted-provider-v9"),
    ("classification", "PUBLIC"),
])
async def test_redteam_provenance_metadata_swap_blocks_preapproved_effect(
    proposed_lab, field, value,
):
    from uuid import UUID

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        approved = await decide_plan(session, "a", plan_id, 1, "APPROVE")
        evidence_id = UUID(approved.evidence_ids[0])
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    async with sessions() as session:
        async with session.begin():
            row = await session.get(Evidence, evidence_id)
            setattr(row, field, value)
    assert await execute_approved_simulator_plan(
        sessions, "a", incident_id, plan_id,
    ) == "NEEDS_REVIEW"
    async with sessions() as session:
        target = await session.get(SimulatorTarget, ("a", "checkout"))
        assert not target.healthy and target.version == 3
        assert (await session.scalars(select(EffectReceipt))).all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["APPROVE", "REJECT"])
async def test_approval_projection_records_review_not_authority(proposed_lab, decision):
    from sqlalchemy import delete

    from backend.lineage import build_lineage, read_lineage_page
    from backend.lineage_projection import rebuild_evidence_page
    from backend.models import ApprovalGrant, LineageEdge

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        await decide_plan(session, "a", plan_id, 1, decision)
    async with sessions() as session:
        grant = await session.scalar(select(ApprovalGrant))
        row = await session.scalar(select(LineageEdge).where(LineageEdge.from_type == "approval"))
        assert (row.from_id, row.to_id, row.relation) == (grant.id, plan_id, "REVIEWS")
        graph = await build_lineage(session, "a", incident_id)
        assert graph["evidence_projection"] == "MATCHED"
        assert not any(e["relation"] == "AUTHORIZED_BY_GRANT" for e in graph["edges"])
    async with sessions() as session:
        async with session.begin():
            await session.execute(delete(LineageEdge).where(LineageEdge.from_type == "approval"))
    async with sessions() as session:
        assert (await read_lineage_page(session, "a", incident_id, "approval"))["evidence_projection"] == "STALE_OR_MISSING"
    async with sessions() as session:
        async with session.begin():
            assert await rebuild_evidence_page(session, "b", incident_id, "approval") is None
            assert (await rebuild_evidence_page(session, "a", incident_id, "approval"))["processed"] == 1
    async with sessions() as session:
        assert (await read_lineage_page(session, "a", incident_id, "approval"))["evidence_projection"] == "MATCHED"


@pytest.mark.asyncio
async def test_effect_projection_tracks_actual_lab_dispatch_and_detects_relation_drift(proposed_lab):
    from sqlalchemy import delete

    from backend.lineage import build_lineage, read_lineage_page
    from backend.lineage_projection import rebuild_evidence_page
    from backend.models import LineageEdge

    sessions, incident_id, plan_id = proposed_lab
    async with sessions() as session:
        await decide_plan(session, "a", plan_id, 1, "APPROVE")
    assert (await execute_suite(sessions)).state == "LAB_PASS"
    assert await execute_approved_simulator_plan(sessions, "a", incident_id, plan_id) == "VERIFIED"
    async with sessions() as session:
        rows = (await session.scalars(select(LineageEdge).where(LineageEdge.from_type == "effect"))).all()
        assert {row.relation for row in rows} == {"AUTHORIZED_BY", "AUTHORIZED_BY_GRANT"}
        graph = await build_lineage(session, "a", incident_id)
        assert graph["evidence_projection"] == "MATCHED"
    async with sessions() as session:
        async with session.begin():
            row = await session.scalar(select(LineageEdge).where(LineageEdge.relation == "AUTHORIZED_BY"))
            row.relation = "REFERENCES_PLAN"
    async with sessions() as session:
        graph = await build_lineage(session, "a", incident_id)
        assert graph["evidence_projection"] == "STALE_OR_MISSING"
        assert (await read_lineage_page(session, "a", incident_id, "effect"))["evidence_projection"] == "STALE_OR_MISSING"
        assert any(edge["relation"] == "AUTHORIZED_BY" for edge in graph["edges"])
    async with sessions() as session:
        async with session.begin():
            assert await rebuild_evidence_page(session, "b", incident_id, "effect") is None
            assert (await rebuild_evidence_page(session, "a", incident_id, "effect"))["processed"] == 1
    async with sessions() as session:
        assert (await build_lineage(session, "a", incident_id))["evidence_projection"] == "MATCHED"
    async with sessions() as session:
        async with session.begin():
            await session.execute(delete(LineageEdge).where(LineageEdge.from_type == "effect"))
    async with sessions() as session:
        assert (await build_lineage(session, "a", incident_id))["evidence_projection"] == "STALE_OR_MISSING"


@pytest.mark.asyncio
async def test_plan_preview_binds_explicit_policy_version_and_assignment(proposed_lab):
    from httpx import ASGITransport, AsyncClient

    from backend.api import app
    from backend.database import get_session
    from backend.models import PolicyAssignment
    from backend.settings import Settings, get_settings

    sessions, incident_id, plan_id = proposed_lab

    async def override_session():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: Settings(local_token="plan-p2", review_epoch=3)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get(
                f"/v1/plans/{plan_id}",
                headers={"X-Tenant-Id": "a", "X-OpsBlaze-Token": "plan-p2"},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["policy_id"] == "simulator-lab-route-v1"
            assert body["policy_version"] == "simulator-lab-route-v1@epoch-3"
    finally:
        app.dependency_overrides.clear()

    # Missing or unpinned policy assignment blocks plan approval cleanly.
    async with sessions() as session:
        async with session.begin():
            assignment = await session.get(PolicyAssignment, ("a", incident_id))
            await session.delete(assignment)
    async with sessions() as session:
        with pytest.raises(PlanConflict, match="policy"):
            await decide_plan(session, "a", plan_id, 1, "APPROVE")
