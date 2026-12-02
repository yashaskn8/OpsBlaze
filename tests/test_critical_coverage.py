"""Targeted branch-coverage tests for critical admission, approval, revocation, outbox, and dispatch paths."""

import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from temporalio.client import WorkflowExecutionStatus
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from backend.models import (
    ApprovalGrant,
    IdentityProviderEvent,
    Incident,
    IncidentPlan,
)
from backend.plans import (
    PlanConflict,
    decide_plan,
    execute_approved_simulator_plan,
    revoke_approval,
)
from backend.schemas import IncidentCreate
from backend.security.revocation import revoke_identity
from backend.services import (
    VersionConflict,
    acknowledge_review,
    admit_incident,
    enforce_active_capacity,
    request_cancellation,
    reserve_admission_slot,
)
from backend.settings import Settings
from backend.workers import dispatcher, lineage_rebuild
from backend.workers.outbox import acknowledge_claim, claim_intent, claim_intent_batch


@pytest.mark.asyncio
async def test_revocation_validation_replay_and_grant_cascade(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(ValueError, match="self-revoke"):
        async with sessions() as s:
            await revoke_identity(s, "t1", "alice", "alice", "compromised key")

    with pytest.raises(ValueError, match="8–256 characters"):
        async with sessions() as s:
            await revoke_identity(s, "t1", "alice", "sec-admin", "short")

    with pytest.raises(ValueError, match="invalid signed event digest"):
        async with sessions() as s:
            await revoke_identity(s, "t1", "alice", "sec-admin", "valid reason text", event_digest="bad")

    digest_a = "a" * 64
    digest_b = "b" * 64
    plan_id = uuid4()
    grant_id = uuid4()
    inc_id = uuid4()
    now = datetime.now(UTC)
    async with sessions() as s:
        async with s.begin():
            s.add(Incident(id=inc_id, tenant_id="t1", client_key="k1", request_sha256="f" * 64, target_id="checkout"))
            s.add(IncidentPlan(
                id=plan_id, tenant_id="t1", incident_id=inc_id, target_id="checkout",
                expected_version=1, action_id="SIMULATOR_MARK_HEALTHY", status="APPROVED",
                version=2, plan_digest="d" * 64, evidence_ids=["e1", "e2"],
            ))
            s.add(ApprovalGrant(
                id=grant_id, tenant_id="t1", plan_id=plan_id,
                plan_digest="d" * 64, reviewer_id="alice",
                scope="SIMULATOR_MARK_HEALTHY", decision="APPROVE",
                state="APPROVED", reason="valid revocation check",
                version=1, expires_at=now + timedelta(minutes=10),
            ))

    async with sessions() as s:
        revoked, count = await revoke_identity(
            s, "t1", "alice", "sec-admin", "compromised reviewer credential", event_digest=digest_a,
        )
    assert count == 1
    assert revoked.actor_id == "alice"

    async with sessions() as s:
        grant = await s.get(ApprovalGrant, grant_id)
        plan = await s.get(IncidentPlan, plan_id)
        assert grant.state == "REVOKED"
        assert plan.status == "REVOKED"

    # Replaying same digest returns 0 without duplicating revocations
    async with sessions() as s:
        revoked2, count2 = await revoke_identity(
            s, "t1", "alice", "sec-admin", "compromised reviewer credential", event_digest=digest_a,
        )
    assert count2 == 0 and revoked2.actor_id == "alice"

    # Second distinct digest on already-revoked actor records event idempotently
    async with sessions() as s:
        revoked3, count3 = await revoke_identity(
            s, "t1", "alice", "sec-admin", "compromised reviewer credential", event_digest=digest_b,
        )
    assert count3 == 0 and revoked3.actor_id == "alice"

    # Replaying digest for a different tenant/actor fails closed
    with pytest.raises(ValueError, match="identity mismatch"):
        async with sessions() as s:
            await revoke_identity(
                s, "t1", "bob", "sec-admin", "compromised reviewer credential", event_digest=digest_a,
            )

    # Orphan event ledger entry without RevokedIdentity fails closed
    orphan_digest = "c" * 64
    async with sessions() as s:
        async with s.begin():
            s.add(IdentityProviderEvent(event_digest=orphan_digest, tenant_id="t1", actor_id="ghost"))
    with pytest.raises(ValueError, match="no revocation"):
        async with sessions() as s:
            await revoke_identity(
                s, "t1", "ghost", "sec-admin", "compromised reviewer credential", event_digest=orphan_digest,
            )


@pytest.mark.asyncio
async def test_services_edge_limits_and_state_conflicts(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(ValueError, match="positive"):
        async with sessions() as s:
            await reserve_admission_slot(s, "t1", limit=0)

    bad_settings = Settings(_env_file=None, max_active_incidents_per_tenant=0, max_active_incidents_global=10)
    with pytest.raises(ValueError, match="positive"):
        async with sessions() as s:
            await enforce_active_capacity(s, "t1", settings=bad_settings)

    # Missing incident returns None on cancel / ack review
    async with sessions() as s:
        assert await request_cancellation(s, "t1", uuid4(), 1) is None
    async with sessions() as s:
        assert await acknowledge_review(s, "t1", uuid4(), 1) is None

    async with sessions() as s:
        inc = await admit_incident(s, "t1", "ck1", IncidentCreate(target_id="checkout"))

    with pytest.raises(VersionConflict, match="version changed"):
        async with sessions() as s:
            await request_cancellation(s, "t1", inc.id, 99)

    with pytest.raises(VersionConflict, match="not awaiting review"):
        async with sessions() as s:
            await acknowledge_review(s, "t1", inc.id, inc.status_version)

    # Cancel once -> CANCEL_REQUESTED, second attempt is past cancellable checkpoint
    async with sessions() as s:
        cancelled = await request_cancellation(s, "t1", inc.id, 1)
    assert cancelled.status_projection == "CANCEL_REQUESTED"
    with pytest.raises(VersionConflict, match="cancellable checkpoint"):
        async with sessions() as s:
            await request_cancellation(s, "t1", inc.id, 2)


@pytest.mark.asyncio
async def test_outbox_validation_and_claim_edges(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(ValueError, match="domain"):
        await claim_intent_batch(sessions, domain="other")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="between 1 and 20"):
        await claim_intent_batch(sessions, limit=0)
    with pytest.raises(ValueError, match="between 1 and 20"):
        await claim_intent_batch(sessions, limit=21)
    assert await claim_intent(sessions) is None

    async with sessions() as s:
        inc = await admit_incident(s, "t1", "ob1", IncidentCreate(target_id="checkout"))
    claim = await claim_intent(sessions, tenant_filter="t1")
    assert claim is not None and claim[2] == str(inc.id)
    # Wrong attempt cannot acknowledge; right attempt succeeds once
    stale = (*claim[:5], 999)
    assert not await acknowledge_claim(sessions, stale)
    assert await acknowledge_claim(sessions, claim)
    assert not await acknowledge_claim(sessions, claim)


@pytest.mark.asyncio
async def test_dispatcher_variants_and_error_branches(sessions_fixture, monkeypatch):
    sessions = sessions_fixture
    client = AsyncMock()
    iid = str(uuid4())
    pid = str(uuid4())

    # WorkflowAlreadyStartedError is swallowed cleanly
    client.start_workflow.side_effect = WorkflowAlreadyStartedError("wid", "IncidentWorkflow")
    await dispatcher.deliver_intent(client, (1, "t1", iid, "START_WORKFLOW", None))
    await dispatcher.deliver_intent(client, (2, "t1", iid, "MANUAL_INVESTIGATE", None))

    # Signals
    handle = AsyncMock()
    client.get_workflow_handle = lambda *_args, **_kw: handle
    await dispatcher.deliver_intent(client, (3, "t1", iid, "CANCEL_WORKFLOW", None))
    await dispatcher.deliver_intent(client, (4, "t1", iid, "ACKNOWLEDGE_REVIEW", None))
    await dispatcher.deliver_intent(client, (5, "t1", iid, "PLAN_DECIDED", {"plan_id": pid, "approved": True}))
    assert handle.signal.await_count == 3

    # OPERATOR_HANDOFF NOT_FOUND fallback to COMPLETED + NEEDS_REVIEW succeeds
    handle.signal.side_effect = RPCError("not found", RPCStatusCode.NOT_FOUND, b"")
    handle.describe.return_value = type("Desc", (), {
        "id": dispatcher.workflow_id("t1", uuid4()) if False else f"opsblaze/t1/{iid}",
        "workflow_type": "IncidentWorkflow",
        "status": WorkflowExecutionStatus.COMPLETED,
        "run_id": "run-1",
    })()
    handle.result.return_value = "NEEDS_REVIEW"
    await dispatcher.deliver_intent(client, (6, "t1", iid, "OPERATOR_HANDOFF", None))

    # Non-NOT_FOUND RPCError re-raises
    handle.signal.side_effect = RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b"")
    with pytest.raises(RPCError):
        await dispatcher.deliver_intent(client, (7, "t1", iid, "OPERATOR_HANDOFF", None))

    # Invalid payloads & unsupported kinds
    for intent in (
        (8, "t1", iid, "PLAN_DECIDED", None),
        (9, "t1", iid, "PLAN_DECIDED", {"plan_id": "not-a-uuid", "approved": True}),
        (10, "t1", iid, "PLAN_DECIDED", {"plan_id": pid.upper(), "approved": True}),
        (11, "t1", iid, "UNKNOWN_KIND", None),
    ):
        with pytest.raises(ValueError):
            await dispatcher.deliver_intent(client, intent)

    # Empty claim, claim failure, and item timeout handling
    assert not await dispatcher.dispatch_once(client, sessions)
    monkeypatch.setattr(dispatcher, "claim_intent", AsyncMock(side_effect=RuntimeError("db down")))
    assert not await dispatcher.dispatch_once(client, sessions)
    monkeypatch.setattr(dispatcher, "claim_intent_batch", AsyncMock(side_effect=RuntimeError("db down")))
    assert await dispatcher.dispatch_batch(client, sessions) == 0
    monkeypatch.setattr(dispatcher, "_deliver_and_ack_inner", AsyncMock(side_effect=TimeoutError()))
    await dispatcher._deliver_and_ack(client, sessions, (12, "t1", iid, "START_WORKFLOW", None, 1))


@pytest.mark.asyncio
async def test_plans_validation_and_revocation_edges(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(PlanConflict, match="unsupported decision"):
        async with sessions() as s:
            await decide_plan(s, "t1", uuid4(), 1, "MAYBE")
    with pytest.raises(PlanConflict, match="epoch"):
        async with sessions() as s:
            await decide_plan(s, "t1", uuid4(), 1, "APPROVE", review_epoch=0)
    with pytest.raises(PlanConflict, match="8–256"):
        async with sessions() as s:
            await decide_plan(s, "t1", uuid4(), 1, "APPROVE", reason="no")
    with pytest.raises(PlanConflict, match="8–256"):
        async with sessions() as s:
            await revoke_approval(s, "t1", uuid4(), 1, "revoker", "short")
    async with sessions() as s:
        assert await revoke_approval(s, "t1", uuid4(), 1, "revoker", "valid revocation reason") is None

    # Execute guard checks on missing or invalid plan
    assert await execute_approved_simulator_plan(sessions, "t1", uuid4(), uuid4()) == "NEEDS_REVIEW"

    # Expired grant & wrong review epoch fail closed cleanly
    pid = uuid4()
    gid = uuid4()
    iid = uuid4()
    async with sessions() as s:
        async with s.begin():
            s.add(Incident(id=iid, tenant_id="t1", client_key="p1", request_sha256="e" * 64, target_id="checkout"))
            s.add(IncidentPlan(
                id=pid, tenant_id="t1", incident_id=iid, target_id="checkout",
                expected_version=1, action_id="SIMULATOR_MARK_HEALTHY", status="APPROVED",
                version=2, plan_digest="d" * 64, evidence_ids=["a", "b"], review_epoch=1,
            ))
            s.add(ApprovalGrant(
                id=gid, tenant_id="t1", plan_id=pid,
                plan_digest="d" * 64, reviewer_id="rev",
                scope="SIMULATOR_MARK_HEALTHY", decision="APPROVE",
                state="APPROVED", reason="expired grant check", version=1,
                expires_at=datetime.now(UTC) - timedelta(seconds=5),
            ))
    assert await execute_approved_simulator_plan(sessions, "t1", iid, pid) == "NEEDS_REVIEW"

    with pytest.raises(PlanConflict, match="version changed"):
        async with sessions() as s:
            await revoke_approval(s, "t1", gid, 99, "revoker", "valid revocation reason")

    async with sessions() as s:
        async with s.begin():
            plan = await s.get(IncidentPlan, pid)
            plan.status = "REJECTED"
    with pytest.raises(PlanConflict, match="longer available"):
        async with sessions() as s:
            await revoke_approval(s, "t1", gid, 1, "revoker", "valid revocation reason")


@pytest.mark.asyncio
async def test_lineage_rebuild_cli_paths(sessions_fixture, monkeypatch, capsys):
    sessions = sessions_fixture
    async with sessions() as s:
        inc = await admit_incident(s, "t1", "lr1", IncidentCreate(target_id="checkout"))
    monkeypatch.setattr(lineage_rebuild, "get_session_maker", lambda: sessions)

    # Orphan cleanup with cursor fails arg validation
    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(inc.id), "--kind", "orphans", "--cursor", str(uuid4())])
    with pytest.raises(SystemExit) as exc:
        await lineage_rebuild.main()
    assert exc.value.code == 2

    # Valid orphan cleanup + valid page rebuild + missing incident exit 1
    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(inc.id), "--kind", "orphans"])
    await lineage_rebuild.main()
    assert '"more": false' in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(inc.id), "--kind", "hypothesis"])
    await lineage_rebuild.main()
    assert '"processed": 0' in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(uuid4()), "--kind", "hypothesis"])
    with pytest.raises(SystemExit) as exc2:
        await lineage_rebuild.main()
    assert exc2.value.code == 1
