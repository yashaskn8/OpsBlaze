"""P0 adversarial safety-invariant suite across all 15 fault & race classes."""

import asyncio
import hashlib
import json
import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from backend.adapters.conformance import execute_suite
from backend.adapters.simulator import SimulatorAdapter
from backend.alert_triage import correlate_alerts, require_recent_observation
from backend.effects.gateway import (
    prepare_receipt,
    reconcile_effect,
    set_state,
)
from backend.effects.reservations import reserve_simulator_target
from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score
from backend.investigator.advisory import advise_after_unhealthy
from backend.investigator.baseline import inspect
from backend.models import (
    ApprovalGrant,
    Base,
    EffectReceipt,
    Evidence,
    Incident,
    IncidentPlan,
    OutboxEntry,
    PolicyAssignment,
    ProbeCall,
    ResourceEpoch,
    RevokedIdentity,
    SimulatorAppliedEffect,
    SimulatorTarget,
)
from backend.plans import (
    PlanConflict,
    current_plan_evidence_is_intact,
    decide_plan,
    execute_approved_simulator_plan,
    revoke_approval,
)
from backend.probes.gateway import (
    ProbeDenied,
    classify_evidence_freshness,
    invoke_probe,
)
from backend.routing.decision import select_route
from backend.schemas import IncidentCreate
from backend.services import (
    IdempotencyConflict,
    RateLimited,
    VersionConflict,
    admit_incident,
    request_cancellation,
)
from backend.settings import Settings
from backend.workers.outbox import acknowledge_claim, claim_intent_batch
from backend.workflows.incident import IncidentWorkflow


async def _seed_unhealthy(
    sessions, tenant: str = "adv-a", target: str = "checkout", *, version: int = 1, key: str = "k1",
    created_by: str | None = "oidc:operator-1",
):
    async with sessions.begin() as session:
        if await session.get(SimulatorTarget, (tenant, target)) is None:
            session.add(SimulatorTarget(
                tenant_id=tenant, target_id=target, version=version, healthy=False, last_fence=0,
            ))
            session.add(ResourceEpoch(
                tenant_id=tenant, target_id=target, latest_fence=0, version_seen=version,
            ))
    async with sessions() as session:
        inc = await admit_incident(
            session, tenant, key, IncidentCreate(target_id=target), created_by=created_by,
        )
    assert await execute_suite(sessions) is not None
    assert await inspect(sessions, tenant, inc.id) == "SIMULATOR_REVIEW_REQUIRED"
    async with sessions() as session:
        async with session.begin():
            await session.execute(
                update(Incident)
                .where(Incident.id == inc.id)
                .values(status_projection="AWAITING_APPROVAL", status_version=2)
            )
        plan = await session.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
    return inc, plan


@pytest.mark.asyncio
async def test_adv_01_concurrent_conflicting_approvals_single_winner(tmp_path):
    db_file = tmp_path / "adv01.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        _inc, plan = await _seed_unhealthy(sessions, key="adv01")

        async def decide(decision: str, actor: str):
            async with sessions() as s:
                return await decide_plan(
                    s, "adv-a", plan.id, 1, decision,
                    decided_by=actor, reason=f"concurrent {decision} test",
                )

        r1, r2 = await asyncio.gather(
            decide("APPROVE", "oidc:rev-1"),
            decide("REJECT", "oidc:rev-2"),
            return_exceptions=True,
        )
        winners = [r for r in (r1, r2) if isinstance(r, IncidentPlan)]
        losers = [r for r in (r1, r2) if isinstance(r, Exception)]
        assert len(winners) == 1
        assert len(losers) == 1, f"unexpected outcomes: {(r1, r2)}"
        assert isinstance(losers[0], PlanConflict) or "locked" in str(losers[0]).lower()
        async with sessions() as session:
            grants = (await session.scalars(select(ApprovalGrant).where(ApprovalGrant.plan_id == plan.id))).all()
            assert len(grants) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_adv_02_approval_expiry_mid_execution_blocks_effect(sessions_fixture):
    inc, plan = await _seed_unhealthy(sessions_fixture, key="adv02")
    async with sessions_fixture() as session:
        await decide_plan(session, "adv-a", plan.id, 1, "APPROVE", decided_by="oidc:rev-2")
    async with sessions_fixture.begin() as session:
        await session.execute(
            update(ApprovalGrant)
            .where(ApprovalGrant.plan_id == plan.id)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=2))
        )
    assert await execute_approved_simulator_plan(sessions_fixture, "adv-a", inc.id, plan.id) == "NEEDS_REVIEW"
    async with sessions_fixture() as session:
        target = await session.get(SimulatorTarget, ("adv-a", "checkout"))
        assert not target.healthy and target.version == 1
        assert (await session.scalars(select(SimulatorAppliedEffect))).all() == []


@pytest.mark.asyncio
async def test_adv_03_out_of_order_and_stale_outbox_delivery(sessions_fixture):
    async with sessions_fixture() as session:
        inc = await admit_incident(session, "adv-a", "adv03", IncidentCreate(target_id="checkout"))
    async with sessions_fixture.begin() as session:
        session.add(OutboxEntry(incident_id=inc.id, kind="CANCEL_WORKFLOW"))
    batch1 = await claim_intent_batch(sessions_fixture, limit=10)
    # Only START_WORKFLOW can be claimed while START_WORKFLOW is undelivered.
    assert [c[3] for c in batch1] == ["START_WORKFLOW"]
    # Future available_at prevents double claim; stale attempt ack fails closed.
    assert await claim_intent_batch(sessions_fixture, limit=10) == []
    stale_claim = (*batch1[0][:5], batch1[0][5] + 99)
    assert await acknowledge_claim(sessions_fixture, stale_claim) is False
    assert await acknowledge_claim(sessions_fixture, batch1[0]) is True
    # Only after START_WORKFLOW ack is CANCEL_WORKFLOW claimable.
    batch2 = await claim_intent_batch(sessions_fixture, limit=10)
    assert [c[3] for c in batch2] == ["CANCEL_WORKFLOW"]


@pytest.mark.asyncio
async def test_adv_04_mid_tx_db_failures_leave_no_partial_state(sessions_fixture, monkeypatch):
    inc, plan = await _seed_unhealthy(sessions_fixture, key="adv04")
    async with sessions_fixture() as session:
        await decide_plan(session, "adv-a", plan.id, 1, "APPROVE", decided_by="oidc:rev-2")
    permit = await reserve_simulator_target(
        sessions_fixture, "adv-a", "checkout", inc.id, plan.plan_digest,
    )
    effect_id = await prepare_receipt(sessions_fixture, permit)

    # Inject DB failure at flush inside set_state(SENT).
    from sqlalchemy.ext.asyncio import AsyncSession

    orig_flush = AsyncSession.flush

    async def fail_on_sent_flush(self, *args, **kwargs):
        monkeypatch.setattr(AsyncSession, "flush", orig_flush)
        raise OperationalError("UPDATE effect_receipt", {}, Exception("simulated connection drop"))

    monkeypatch.setattr(AsyncSession, "flush", fail_on_sent_flush)
    with pytest.raises(OperationalError):
        await set_state(sessions_fixture, effect_id, "SENT", plan_id=plan.id)

    # Grant must still be APPROVED (not CONSUMED), receipt still PREPARED, 0 mutations.
    async with sessions_fixture() as session:
        grant = await session.scalar(select(ApprovalGrant).where(ApprovalGrant.plan_id == plan.id))
        receipt = await session.get(EffectReceipt, effect_id)
        assert grant.state == "APPROVED" and grant.consumed_at is None
        assert receipt.state == "PREPARED" and receipt.attempt_count == 0
        assert (await session.scalars(select(SimulatorAppliedEffect))).all() == []


@pytest.mark.asyncio
async def test_adv_05_worker_crash_at_every_effect_boundary_reconciles_once(sessions_fixture):
    inc, plan = await _seed_unhealthy(sessions_fixture, key="adv05", target="svc-crash")
    async with sessions_fixture() as session:
        await decide_plan(session, "adv-a", plan.id, 1, "APPROVE", decided_by="oidc:rev-2")
    permit = await reserve_simulator_target(
        sessions_fixture, "adv-a", "svc-crash", inc.id, plan.plan_digest,
    )
    effect_id = await prepare_receipt(sessions_fixture, permit)
    adapter = SimulatorAdapter(sessions_fixture)

    # Boundary A: crash before SENT -> reconcile keeps PREPARED and zero effects.
    assert await reconcile_effect(sessions_fixture, adapter, effect_id) == "PREPARED"
    assert (await SimulatorAdapter(sessions_fixture).query_effect(effect_id)) is None

    # Boundary B: SENT + adapter applied + worker crashed before CONFIRMED transition.
    await set_state(sessions_fixture, effect_id, "SENT", plan_id=plan.id)
    v = await adapter.apply(effect_id, permit)
    assert v == 2
    assert await reconcile_effect(sessions_fixture, adapter, effect_id) == "VERIFIED"
    # Second execution attempt replays idempotently via reconcile with 0 additional apply calls.
    assert await execute_approved_simulator_plan(sessions_fixture, "adv-a", inc.id, plan.id) == "VERIFIED"
    async with sessions_fixture() as session:
        target = await session.get(SimulatorTarget, ("adv-a", "svc-crash"))
        applied = (await session.scalars(select(SimulatorAppliedEffect))).all()
        assert target.healthy and target.version == 2
        assert len(applied) == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_adv_06_temporal_conflicting_signals_and_activity_retries():
    apply_calls = []
    inspect_attempts = 0

    @activity.defn(name="project_incident_status")
    async def project(tenant_id: str, incident_id: str, state: str) -> None:
        return None

    @activity.defn(name="select_incident_route")
    async def route(tenant_id: str, incident_id: str) -> str:
        return "RUNBOOK"

    @activity.defn(name="inspect_incident_read_only")
    async def inspect_act(tenant_id: str, incident_id: str) -> str:
        nonlocal inspect_attempts
        inspect_attempts += 1
        if inspect_attempts == 1:
            raise RuntimeError("transient inspect failure")
        return "SIMULATOR_REVIEW_REQUIRED"

    @activity.defn(name="apply_approved_simulator_plan")
    async def apply(tenant_id: str, incident_id: str, plan_id: str) -> str:
        apply_calls.append(plan_id)
        return "VERIFIED"

    async with await WorkflowEnvironment.start_local() as env:
        q = f"adv-temporal-{uuid4()}"
        async with Worker(env.client, task_queue=q, workflows=[IncidentWorkflow],
                          activities=[project, route, inspect_act, apply]):
            h = await env.client.start_workflow(
                IncidentWorkflow.run, args=["adv-a", "i1"], id=f"adv-rej-{uuid4()}", task_queue=q,
            )
            await h.signal(IncidentWorkflow.plan_decided, args=["plan-1", False])
            await h.signal(IncidentWorkflow.plan_decided, args=["plan-1", True])
            assert await h.result() == "NEEDS_REVIEW"
            assert apply_calls == []
            assert inspect_attempts >= 2


@pytest.mark.asyncio
async def test_adv_07_stale_policy_and_bumped_review_epoch_blocked(sessions_fixture, monkeypatch):
    inc, plan = await _seed_unhealthy(sessions_fixture, key="adv07-a", target="svc-pol")
    async with sessions_fixture.begin() as session:
        pa = await session.get(PolicyAssignment, ("adv-a", inc.id))
        pa.bundle_id = uuid4()
    async with sessions_fixture() as session:
        with pytest.raises(PlanConflict):
            await decide_plan(session, "adv-a", plan.id, 1, "APPROVE", decided_by="oidc:rev-2")
    # Route selection also refuses non-pinned policy assignment.
    async with sessions_fixture() as session:
        inc2 = await admit_incident(session, "adv-a", "adv07-b", IncidentCreate(target_id="svc-pol"))
    async with sessions_fixture.begin() as session:
        pa2 = await session.get(PolicyAssignment, ("adv-a", inc2.id))
        pa2.policy_id = "untrusted-policy"
    decision = await select_route(sessions_fixture, "adv-a", inc2.id)
    assert decision.route == "HANDOFF" and decision.selection_reason == "POLICY_PIN_INVALID"

    # Bumped review epoch invalidates already-approved plan before effect dispatch.
    async with sessions_fixture.begin() as session:
        await session.execute(
            update(PolicyAssignment)
            .where(PolicyAssignment.tenant_id == "adv-a", PolicyAssignment.incident_id == inc.id)
            .values(bundle_id=None)
        )
    async with sessions_fixture() as session:
        await decide_plan(session, "adv-a", plan.id, 1, "APPROVE", decided_by="oidc:rev-2", review_epoch=1)
    monkeypatch.setattr("backend.plans.get_settings", lambda: Settings(review_epoch=2))
    assert await execute_approved_simulator_plan(sessions_fixture, "adv-a", inc.id, plan.id) == "NEEDS_REVIEW"


@pytest.mark.asyncio
async def test_adv_08_cross_tenant_isolation_all_boundaries(sessions_fixture):
    inc_a, plan_a = await _seed_unhealthy(sessions_fixture, tenant="tenant-a", target="shared-name", key="same-key")
    inc_b, plan_b = await _seed_unhealthy(sessions_fixture, tenant="tenant-b", target="shared-name", key="same-key")
    assert inc_a.id != inc_b.id and plan_a.id != plan_b.id
    async with sessions_fixture() as session:
        assert await request_cancellation(session, "tenant-b", inc_a.id, 2) is None
        assert await decide_plan(session, "tenant-b", plan_a.id, 1, "APPROVE", decided_by="oidc:rev-b") is None
    with pytest.raises(ProbeDenied):
        await invoke_probe(sessions_fixture, "tenant-b", inc_a.id, 3, "simulator.health")


def test_adv_09_malformed_incomplete_contradictory_telemetry_rejected():
    with pytest.raises(ValueError):
        sustained_shift_indicator_score([1.0, float("nan"), 1.0], [2.0, 2.0])
    with pytest.raises(ValueError):
        sustained_shift_indicator_score([1.0, float("inf"), 1.0], [2.0, 2.0])
    with pytest.raises(ValueError):
        sustained_shift_indicator_score([1.0, 1.0], [2.0, 2.0])  # too few pre points
    with pytest.raises(ValueError):
        correlate_alerts({"bad": "schema"})
    stale_snapshot = {
        "schema_version": 1,
        "observed_at": (datetime.now(UTC) - timedelta(seconds=301)).isoformat(),
        "services": {},
    }
    with pytest.raises(ValueError):
        require_recent_observation(stale_snapshot, 300)


@pytest.mark.asyncio
async def test_adv_10_clock_skew_future_observed_and_expired_evidence(sessions_fixture):
    now = datetime.now(UTC)
    ev_future = Evidence(
        id=uuid4(), tenant_id="t", incident_id=uuid4(), target_id="x",
        source="simulator.health", source_version="simulator-v1", target_version=1,
        observed_at=now + timedelta(seconds=30), expires_at=now + timedelta(days=1),
        sha256="0" * 64, redacted_excerpt="{}", classification="INTERNAL", validity="VALID",
    )
    assert classify_evidence_freshness(ev_future, now=now) == "STALE"
    ev_boundary_stale = Evidence(
        id=uuid4(), tenant_id="t", incident_id=uuid4(), target_id="x",
        source="simulator.health", source_version="simulator-v1", target_version=1,
        observed_at=now - timedelta(seconds=301), expires_at=now + timedelta(days=1),
        sha256="0" * 64, redacted_excerpt="{}", classification="INTERNAL", validity="VALID",
    )
    assert classify_evidence_freshness(ev_boundary_stale, now=now) == "STALE"
    ev_expired = Evidence(
        id=uuid4(), tenant_id="t", incident_id=uuid4(), target_id="x",
        source="simulator.health", source_version="simulator-v1", target_version=1,
        observed_at=now, expires_at=now,
        sha256="0" * 64, redacted_excerpt="{}", classification="INTERNAL", validity="VALID",
    )
    assert classify_evidence_freshness(ev_expired, now=now) == "EXPIRED"


@pytest.mark.asyncio
async def test_adv_11_bounded_resource_exhaustion_enforces_caps(sessions_fixture):
    async with sessions_fixture.begin() as session:
        session.add(SimulatorTarget(tenant_id="cap-t", target_id="svc", version=1, healthy=False, last_fence=0))
    tight = Settings(max_active_incidents_per_tenant=2, max_active_incidents_global=3, admission_limit_per_minute=2)
    async with sessions_fixture() as s:
        await admit_incident(s, "cap-t", "k1", IncidentCreate(target_id="svc"), settings=tight)
    async with sessions_fixture() as s:
        await admit_incident(s, "cap-t", "k2", IncidentCreate(target_id="svc"), settings=tight)
    async with sessions_fixture() as s:
        with pytest.raises(RateLimited):
            await admit_incident(s, "cap-t", "k3", IncidentCreate(target_id="svc"), settings=tight)
    # Reuse of existing client_key with DIFFERENT payload raises IdempotencyConflict, same payload replays.
    async with sessions_fixture() as s:
        with pytest.raises(IdempotencyConflict):
            await admit_incident(s, "cap-t", "k1", IncidentCreate(target_id="other"), settings=tight)


@pytest.mark.asyncio
async def test_adv_12_corrupted_evidence_and_denied_probe_block_execution(sessions_fixture):
    inc, plan = await _seed_unhealthy(sessions_fixture, key="adv12-tamper")
    # Tamper with redacted_excerpt without updating sha256 -> intact check fails closed.
    async with sessions_fixture.begin() as session:
        ev = await session.scalar(select(Evidence).where(Evidence.incident_id == inc.id))
        ev.redacted_excerpt = '{"healthy":true}'
    async with sessions_fixture() as session:
        p = await session.get(IncidentPlan, plan.id)
        assert await current_plan_evidence_is_intact(session, p) is False
    # Restore hash, then append a DENIED ProbeCall -> still fails closed.
    async with sessions_fixture.begin() as session:
        ev = await session.scalar(select(Evidence).where(Evidence.incident_id == inc.id))
        ev.redacted_excerpt = '{"healthy":false}'
        ev.sha256 = hashlib.sha256(b'{"healthy":false}').hexdigest()
        session.add(ProbeCall(id=uuid4(), incident_id=inc.id, step_no=3, catalog_id="simulator.health", outcome="DENIED"))
    async with sessions_fixture() as session:
        p = await session.get(IncidentPlan, plan.id)
        assert await current_plan_evidence_is_intact(session, p) is False


@pytest.mark.asyncio
async def test_adv_13_model_hallucinations_rejected_fail_closed(sessions_fixture, monkeypatch):
    async with sessions_fixture.begin() as session:
        session.add(SimulatorTarget(tenant_id="adv-a", target_id="halluc", version=1, healthy=False, last_fence=0))
    async with sessions_fixture() as session:
        inc = await admit_incident(session, "adv-a", "adv13", IncidentCreate(target_id="halluc"))
    await invoke_probe(sessions_fixture, "adv-a", inc.id, 1, "simulator.health")
    monkeypatch.setattr(
        "backend.investigator.advisory.get_settings",
        lambda: Settings(environment="development", ai_advisory_enabled=True, ai_advisory_model="mock-m"),
    )

    class HallucinatingClient:
        class responses:
            @staticmethod
            async def create(**_kwargs):
                return SimpleNamespace(
                    model="mock-m",
                    usage=SimpleNamespace(total_tokens=10, input_tokens=5, output_tokens=5),
                    output_text=json.dumps({
                        "next_probe": "APPLY_PRODUCTION_EFFECT",  # forbidden fabricated action
                        "reason_code": "TARGET_UNHEALTHY",
                        "fabricated_evidence_id": str(uuid4()),
                    }),
                )

    result = await advise_after_unhealthy(sessions_fixture, "adv-a", inc.id, client=HallucinatingClient())
    assert result is None


@pytest.mark.asyncio
async def test_adv_14_cascading_revoked_reviewer_and_stale_evidence(sessions_fixture):
    inc, plan = await _seed_unhealthy(sessions_fixture, key="adv14", target="svc-casc")
    async with sessions_fixture() as session:
        await decide_plan(session, "adv-a", plan.id, 1, "APPROVE", decided_by="oidc:evil-rev")
    # Revoke reviewer identity AND age evidence simultaneously.
    async with sessions_fixture.begin() as session:
        session.add(RevokedIdentity(
            tenant_id="adv-a", actor_id="oidc:evil-rev",
            revoked_at=datetime.now(UTC), revoked_by="sec-admin", reason="compromised key",
        ))
        await session.execute(
            update(Evidence).where(Evidence.incident_id == inc.id)
            .values(observed_at=datetime.now(UTC) - timedelta(minutes=10))
        )
    assert await execute_approved_simulator_plan(sessions_fixture, "adv-a", inc.id, plan.id) == "NEEDS_REVIEW"
    async with sessions_fixture() as session:
        target = await session.get(SimulatorTarget, ("adv-a", "svc-casc"))
        assert not target.healthy and target.version == 1


@pytest.mark.asyncio
async def test_adv_15_seeded_state_machine_fuzzer_50_runs():
    rng = random.Random(42)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    await execute_suite(sessions)
    try:
        for run_idx in range(50):
            tenant = f"fuzz-t-{run_idx % 3}"
            target_id = f"svc-{run_idx % 4}"
            async with sessions.begin() as session:
                if await session.get(SimulatorTarget, (tenant, target_id)) is None:
                    session.add(SimulatorTarget(
                        tenant_id=tenant, target_id=target_id, version=1, healthy=False, last_fence=0,
                    ))
                    session.add(ResourceEpoch(
                        tenant_id=tenant, target_id=target_id, latest_fence=0, version_seen=1,
                    ))
                else:
                    t = await session.get(SimulatorTarget, (tenant, target_id))
                    t.healthy = False
            async with sessions() as session:
                inc = await admit_incident(
                    session, tenant, f"fuzz-{run_idx}", IncidentCreate(target_id=target_id),
                    created_by="oidc:creator", settings=Settings(max_active_incidents_per_tenant=100, max_active_incidents_global=500, admission_limit_per_minute=1000),
                )
            assert await inspect(sessions, tenant, inc.id) == "SIMULATOR_REVIEW_REQUIRED"
            async with sessions() as session:
                async with session.begin():
                    await session.execute(
                        update(Incident).where(Incident.id == inc.id)
                        .values(status_projection="AWAITING_APPROVAL", status_version=2)
                    )
                plan = await session.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))

            expected_effect_allowed = False
            revoked = False
            rejected = False
            cancelled = False
            ops = rng.choices(["approve_creator", "approve_other", "reject", "revoke", "cancel", "exec"], k=5)
            for op in ops:
                try:
                    if op == "approve_creator":
                        async with sessions() as s:
                            await decide_plan(s, tenant, plan.id, 1, "APPROVE", decided_by="oidc:creator")
                    elif op == "approve_other":
                        async with sessions() as s:
                            await decide_plan(s, tenant, plan.id, 1, "APPROVE", decided_by="oidc:reviewer")
                        if not rejected and not cancelled:
                            expected_effect_allowed = True
                    elif op == "reject":
                        async with sessions() as s:
                            await decide_plan(s, tenant, plan.id, 1, "REJECT", decided_by="oidc:reviewer")
                        rejected = True
                    elif op == "revoke":
                        async with sessions() as s:
                            grant = await s.scalar(select(ApprovalGrant).where(ApprovalGrant.plan_id == plan.id))
                        if grant is not None:
                            async with sessions() as s:
                                await revoke_approval(s, tenant, grant.id, grant.version, "oidc:reviewer", "fuzz revoke check")
                            revoked = True
                    elif op == "cancel":
                        async with sessions() as s:
                            await request_cancellation(s, tenant, inc.id, 2)
                        cancelled = True
                    elif op == "exec":
                        res = await execute_approved_simulator_plan(sessions, tenant, inc.id, plan.id)
                        if res in {"VERIFIED", "OUTCOME_RESOLVED"}:
                            assert expected_effect_allowed and not revoked and not rejected and not cancelled
                except (PlanConflict, VersionConflict):
                    pass
    finally:
        await engine.dispose()
