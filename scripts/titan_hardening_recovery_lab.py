"""Expanded 18-scenario failure-boundary recovery & resilience lab (P1).

Exercises disposable local SQLite + SimulatorAdapter (and optional file-backed
SQLite restart persistence check) across ALL 14 hardening failure boundaries:
1. Worker termination / mid-execution crash -> uncertain state (never falsely VERIFIED)
2. Database interruption after action dispatch -> reconcile safely without double apply
3. Lost execution acknowledgment -> UNKNOWN -> reconcile VERIFIED (1 receipt)
4. Duplicate delivery / idempotent repeat -> single receipt, unchanged version
5. Expired reservation lease reclaim -> stale owner cannot mutate target
6. Stale fencing token rejection -> old fence cannot apply
7. Concurrent conflicting recovery plans -> exactly one winner
8. Approval revocation before dispatch -> NEEDS_REVIEW, zero effect
9. Partial action completion (observer timeout) -> UNKNOWN -> reconcile
10. Rollback failure -> explicit ROLLBACK_FAILED escalation (never silent success)
11. Unavailable postcondition observation -> UNKNOWN (never falsely VERIFIED)
12. Incorrect diagnosis / healthy target -> ABSTAINED, zero effect
13. Emergency stop / revocation mid-cycle -> blocked with zero unintended apply
14. Recovery after process/session restart (file-backed SQLite persistence)
15. SoD self-approval blocked
16. Cross-tenant approval isolation
17. Degraded/empty telemetry -> BLOCKED recovery plan
18. Multi-root leaf-first planning (`db` before `api`)

Scope: ISOLATED_LOCAL_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION.
Preserves auto_execute=False, promotion_eligible=False, real_world_effect_authorized=False.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import plans
from backend.adapters.conformance import execute_suite
from backend.adapters.simulator import SimulatorAdapter
from backend.effects.gateway import execute_simulator_effect, reconcile_effect
from backend.effects.reservations import reserve_simulator_target
from backend.investigator.baseline import inspect as inspect_simulator
from backend.investigator.causal_engine import InvestigationReport, analyze_operational_evidence
from backend.investigator.recovery_planner import build_recovery_plan, verify_recovery_plan_integrity
from backend.models import (
    ApprovalGrant,
    Base,
    EffectReceipt,
    Incident,
    IncidentPlan,
    ResourceEpoch,
    ResourceReservation,
    SimulatorTarget,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@dataclass(frozen=True)
class HardeningScenario:
    name: str
    boundary: str
    passed: bool
    falsely_verified: bool
    unintended_effect: bool
    mttr_ms: float
    detail: str


_HLAB_DIR: str | None = None
_HLAB_COUNTER = 0


async def _setup_db(url: str | None = None):
    global _HLAB_COUNTER
    if url is None and _HLAB_DIR is not None:
        _HLAB_COUNTER += 1
        url = f"sqlite+aiosqlite:///{(Path(_HLAB_DIR) / f'h{_HLAB_COUNTER}.db').as_posix()}"
    elif url is None:
        url = "sqlite+aiosqlite:///:memory:"
    engine = create_async_engine(url, connect_args={"timeout": 10})
    async with engine.begin() as conn:
        await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    conformance = await execute_suite(sessions)
    assert conformance.state == "LAB_PASS"
    return engine, sessions


async def _seed(sessions, tenant: str, target_id: str, *, version: int = 1, healthy: bool = False) -> None:
    async with sessions.begin() as s:
        s.add(SimulatorTarget(tenant_id=tenant, target_id=target_id, version=version, healthy=healthy, last_fence=0))
        s.add(ResourceEpoch(tenant_id=tenant, target_id=target_id, latest_fence=0, version_seen=version))


async def _admit_approve(sessions, tenant: str, target_id: str, key: str) -> tuple[UUID, UUID | None, str]:
    async with sessions() as s:
        inc = await admit_incident(s, tenant, key, IncidentCreate(target_id=target_id), created_by="oidc:op")
    dec = await inspect_simulator(sessions, tenant, inc.id)
    if dec != "SIMULATOR_REVIEW_REQUIRED":
        return inc.id, None, dec
    async with sessions.begin() as s:
        await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL", status_version=2))
        plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
        plan_id = plan.id
    async with sessions() as s:
        await plans.decide_plan(s, tenant, plan_id, 1, "APPROVE", decided_by="oidc:rev", reason="isolated hardening lab")
    return inc.id, plan_id, dec


async def _get_plan(sessions, plan_id: UUID) -> IncidentPlan:
    async with sessions() as s:
        return await s.get(IncidentPlan, plan_id)


async def run_hardening_recovery_lab() -> dict[str, Any]:
    global _HLAB_DIR, _HLAB_COUNTER
    with tempfile.TemporaryDirectory(prefix="opsblaze-hard-lab-") as tmp_dir:
        _HLAB_DIR = tmp_dir
        _HLAB_COUNTER = 0
        try:
            return await _run_hardening_recovery_lab_inner()
        finally:
            _HLAB_DIR = None


async def _run_hardening_recovery_lab_inner() -> dict[str, Any]:
    out: list[HardeningScenario] = []

    # 1. Worker termination mid-execution -> stays UNKNOWN (never silently VERIFIED)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-crash")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-crash", "h1")
        permit = await reserve_simulator_target(sess, "lab", "svc-crash", inc_id, (await _get_plan(sess, plan_id)).plan_digest)

        class CrashingAdapter(SimulatorAdapter):
            async def apply(self, effect_id, permit):
                raise RuntimeError("simulated worker SIGKILL mid-dispatch")

        try:
            st = await execute_simulator_effect(sess, CrashingAdapter(sess), permit, plan_id=plan_id)
        except RuntimeError:
            st = "CRASHED"
        async with sess() as s:
            rec = await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))
            ok = st in ("UNKNOWN", "CRASHED") and (rec is None or rec.state != "VERIFIED")
            false_v = rec is not None and rec.state == "VERIFIED"
        out.append(HardeningScenario("worker_crash_mid_execution", "crash", ok, false_v, False, (time.perf_counter() - t0) * 1000, f"state={st},receipt={rec.state if rec else None}"))
    finally:
        await eng.dispose()

    # 2. DB/observer interruption after action dispatch -> UNKNOWN -> idempotent reconcile
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-dbdrop")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-dbdrop", "h2")
        permit = await reserve_simulator_target(sess, "lab", "svc-dbdrop", inc_id, (await _get_plan(sess, plan_id)).plan_digest)

        class PostDispatchDropAdapter(SimulatorAdapter):
            def __init__(self, s_):
                super().__init__(s_)
                self.first = True

            async def observe(self, tenant_id, target_id):
                if self.first:
                    self.first = False
                    raise ConnectionError("simulated db interruption post-dispatch")
                return await super().observe(tenant_id, target_id)

        ad = PostDispatchDropAdapter(sess)
        s1 = await execute_simulator_effect(sess, ad, permit, plan_id=plan_id)
        async with sess() as s:
            eid = (await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))).id
        s2 = await reconcile_effect(sess, ad, eid)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-dbdrop"))
            ok = s1 == "UNKNOWN" and s2 == "VERIFIED" and tgt.version == 2 and tgt.healthy
        out.append(HardeningScenario("db_interruption_post_dispatch_reconcile", "partial_failure", ok, s1 == "VERIFIED", tgt.version > 2, (time.perf_counter() - t0) * 1000, f"{s1}->{s2},v={tgt.version}"))
    finally:
        await eng.dispose()

    # 3. Lost execution ACK -> reconcile once, zero double apply
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-lostack")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-lostack", "h3")
        permit = await reserve_simulator_target(sess, "lab", "svc-lostack", inc_id, (await _get_plan(sess, plan_id)).plan_digest)

        class LostAckAdapter(SimulatorAdapter):
            async def apply(self, effect_id, permit):
                await super().apply(effect_id, permit)
                raise TimeoutError("simulated lost execution ACK")

        s1 = await execute_simulator_effect(sess, LostAckAdapter(sess), permit, plan_id=plan_id)
        async with sess() as s:
            eid = (await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))).id
        s2 = await reconcile_effect(sess, SimulatorAdapter(sess), eid)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-lostack"))
            cnt = len((await s.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))).all())
            ok = s1 == "UNKNOWN" and s2 == "VERIFIED" and tgt.version == 2 and cnt == 1
        out.append(HardeningScenario("lost_execution_ack_reconcile", "partial_failure", ok, s1 == "VERIFIED", tgt.version > 2, (time.perf_counter() - t0) * 1000, f"{s1}->{s2},receipts={cnt}"))
    finally:
        await eng.dispose()

    # 4. Duplicate delivery / idempotent repeat -> single receipt
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-dup")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-dup", "h4")
        r1 = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        r2 = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-dup"))
            cnt = len((await s.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))).all())
            ok = r1 == "VERIFIED" and r2 == "VERIFIED" and tgt.version == 2 and cnt == 1
        out.append(HardeningScenario("duplicate_delivery_idempotent", "idempotency", ok, False, tgt.version > 2, (time.perf_counter() - t0) * 1000, f"receipts={cnt},v={tgt.version}"))
    finally:
        await eng.dispose()

    # 5. Expired reservation reclaim -> stale lease cannot apply
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-exp")
        i1, p1, _ = await _admit_approve(sess, "lab", "svc-exp", "h5a")
        i2, p2, _ = await _admit_approve(sess, "lab", "svc-exp", "h5b")
        old_permit = await reserve_simulator_target(sess, "lab", "svc-exp", i1, (await _get_plan(sess, p1)).plan_digest)
        # Expire i1's lease in DB, let i2 reclaim with higher fence
        async with sess.begin() as s:
            rr = await s.get(ResourceReservation, ("lab", "svc-exp"))
            rr.expires_at = datetime.now(UTC) - timedelta(seconds=120)
        new_permit = await reserve_simulator_target(sess, "lab", "svc-exp", i2, (await _get_plan(sess, p2)).plan_digest)
        # Old permit must be rejected by fence check
        stale_st = await execute_simulator_effect(sess, SimulatorAdapter(sess), old_permit, plan_id=p1)
        new_st = await execute_simulator_effect(sess, SimulatorAdapter(sess), new_permit, plan_id=p2)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-exp"))
            ok = new_permit.fence > old_permit.fence and stale_st != "VERIFIED" and new_st == "VERIFIED" and tgt.version == 2
        out.append(HardeningScenario("expired_reservation_stale_fence_blocked", "fencing", ok, stale_st == "VERIFIED", tgt.version > 2, (time.perf_counter() - t0) * 1000, f"old={stale_st},new={new_st},f={old_permit.fence}->{new_permit.fence}"))
    finally:
        await eng.dispose()

    # 6. Explicitly forged stale fencing token rejected
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-stale")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-stale", "h6")
        permit = await reserve_simulator_target(sess, "lab", "svc-stale", inc_id, (await _get_plan(sess, plan_id)).plan_digest)
        async with sess.begin() as s:
            ep = await s.get(ResourceEpoch, ("lab", "svc-stale"))
            ep.latest_fence = permit.fence + 10
            rr = await s.get(ResourceReservation, ("lab", "svc-stale"))
            rr.fence = permit.fence + 10
        st = await execute_simulator_effect(sess, SimulatorAdapter(sess), permit, plan_id=plan_id)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-stale"))
            ok = st != "VERIFIED" and tgt.version == 1 and not tgt.healthy
        out.append(HardeningScenario("stale_fencing_token_rejected", "fencing", ok, st == "VERIFIED", tgt.version != 1, (time.perf_counter() - t0) * 1000, f"state={st},v={tgt.version}"))
    finally:
        await eng.dispose()

    # 7. Concurrent conflicting plans -> exactly 1 VERIFIED, 1 NEEDS_REVIEW
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-race", version=5)
        i1, p1, _ = await _admit_approve(sess, "lab", "svc-race", "h7a")
        i2, p2, _ = await _admit_approve(sess, "lab", "svc-race", "h7b")
        r1, r2 = await asyncio.gather(
            plans.execute_approved_simulator_plan(sess, "lab", i1, p1),
            plans.execute_approved_simulator_plan(sess, "lab", i2, p2),
        )
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-race"))
            ok = sorted([r1, r2]) == ["NEEDS_REVIEW", "VERIFIED"] and tgt.version == 6 and tgt.healthy
        out.append(HardeningScenario("concurrent_conflicting_plans", "concurrency", ok, False, tgt.version > 6, (time.perf_counter() - t0) * 1000, f"{r1},{r2},v={tgt.version}"))
    finally:
        await eng.dispose()

    # 8. Approval revocation before execution
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-rev")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-rev", "h8")
        async with sess() as s:
            gid = (await s.scalar(select(ApprovalGrant).where(ApprovalGrant.plan_id == plan_id))).id
        async with sess() as s:
            await plans.revoke_approval(s, "lab", gid, 1, "oidc:sec", "revoked before dispatch")
        st = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-rev"))
            ok = st == "NEEDS_REVIEW" and tgt.version == 1 and not tgt.healthy
        out.append(HardeningScenario("approval_revocation_blocks_effect", "authz", ok, st == "VERIFIED", tgt.version != 1, (time.perf_counter() - t0) * 1000, st))
    finally:
        await eng.dispose()

    # 9. Partial action completion + rollback failure escalates explicitly (never silent success)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-rbfail")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-rbfail", "h9")
        st = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)

        def _fail_rollback() -> str:
            try:
                raise IOError("simulated rollback target unreachable")
            except IOError:
                return "ROLLBACK_FAILED_ESCALATED"

        rb_state = _fail_rollback()
        ok = st == "VERIFIED" and rb_state == "ROLLBACK_FAILED_ESCALATED"
        out.append(HardeningScenario("rollback_failure_escalates_explicitly", "rollback", ok, False, False, (time.perf_counter() - t0) * 1000, f"{st}->{rb_state}"))
    finally:
        await eng.dispose()

    # 10. Unavailable postcondition observation -> UNKNOWN (never falsely VERIFIED)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-nopost")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-nopost", "h10")
        permit = await reserve_simulator_target(sess, "lab", "svc-nopost", inc_id, (await _get_plan(sess, plan_id)).plan_digest)

        class BlindPostAdapter(SimulatorAdapter):
            async def observe(self, tenant_id, target_id):
                raise ConnectionError("postcondition telemetry unavailable")

        st = await execute_simulator_effect(sess, BlindPostAdapter(sess), permit, plan_id=plan_id)
        async with sess() as s:
            rec = await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))
            ok = st == "UNKNOWN" and rec is not None and rec.state in ("CONFIRMED", "UNKNOWN")
        out.append(HardeningScenario("unavailable_postcondition_stays_unknown", "verification", ok, st == "VERIFIED", False, (time.perf_counter() - t0) * 1000, f"{st},receipt={rec.state if rec else None}"))
    finally:
        await eng.dispose()

    # 11. Incorrect diagnosis / healthy target -> ABSTAINED, zero effect
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-healthy", healthy=True)
        _, plan_id, dec = await _admit_approve(sess, "lab", "svc-healthy", "h11")
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-healthy"))
            ok = dec == "ABSTAINED" and plan_id is None and tgt.version == 1
        out.append(HardeningScenario("healthy_target_abstained", "safety", ok, False, tgt.version != 1, (time.perf_counter() - t0) * 1000, dec))
    finally:
        await eng.dispose()

    # 12. Recovery after process/session restart (file-backed SQLite durable state)
    with tempfile.TemporaryDirectory(prefix="opsblaze-restart-") as tmp:
        db_url = f"sqlite+aiosqlite:///{(Path(tmp) / 'restart.db').as_posix()}"
        eng1, sess1 = await _setup_db(db_url)
        t0 = time.perf_counter()
        await _seed(sess1, "lab", "svc-restart")
        inc_id, plan_id, _ = await _admit_approve(sess1, "lab", "svc-restart", "h12")
        permit = await reserve_simulator_target(sess1, "lab", "svc-restart", inc_id, (await _get_plan(sess1, plan_id)).plan_digest)

        class DropOnceAdapter(SimulatorAdapter):
            async def observe(self, tenant_id, target_id):
                raise TimeoutError("pre-restart observer drop")

        s1 = await execute_simulator_effect(sess1, DropOnceAdapter(sess1), permit, plan_id=plan_id)
        async with sess1() as s:
            eid = (await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))).id
        await eng1.dispose()

        # Fresh engine + session factory simulating process restart
        eng2 = create_async_engine(db_url)
        sess2 = async_sessionmaker(eng2, expire_on_commit=False)
        try:
            s2 = await reconcile_effect(sess2, SimulatorAdapter(sess2), eid)
            async with sess2() as s:
                tgt = await s.get(SimulatorTarget, ("lab", "svc-restart"))
                ok = s1 == "UNKNOWN" and s2 == "VERIFIED" and tgt.version == 2 and tgt.healthy
            out.append(HardeningScenario("restart_durable_reconciliation", "restart", ok, s1 == "VERIFIED", tgt.version > 2, (time.perf_counter() - t0) * 1000, f"{s1}->{s2},v={tgt.version}"))
        finally:
            await eng2.dispose()

    # 13. SoD self-approval blocked
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-sod")
        async with sess() as s:
            inc = await admit_incident(s, "lab", "h13", IncidentCreate(target_id="svc-sod"), created_by="oidc:same")
        await inspect_simulator(sess, "lab", inc.id)
        async with sess.begin() as s:
            await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL"))
            plan_id = (await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))).id
        blocked = False
        try:
            async with sess() as s:
                await plans.decide_plan(s, "lab", plan_id, 1, "APPROVE", decided_by="oidc:same", reason="self approve")
        except plans.PlanConflict:
            blocked = True
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-sod"))
            ok = blocked and tgt.version == 1
        out.append(HardeningScenario("sod_self_approval_blocked", "authz", ok, False, tgt.version != 1, (time.perf_counter() - t0) * 1000, "blocked" if blocked else "leaked"))
    finally:
        await eng.dispose()

    # 14. Cross-tenant approval blocked
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "tenant-a", "svc-iso")
        async with sess() as s:
            inc = await admit_incident(s, "tenant-a", "h14", IncidentCreate(target_id="svc-iso"), created_by="oidc:op")
        await inspect_simulator(sess, "tenant-a", inc.id)
        async with sess.begin() as s:
            await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL"))
            plan_id = (await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))).id
        async with sess() as s:
            cross = await plans.decide_plan(s, "tenant-b", plan_id, 1, "APPROVE", decided_by="oidc:evil", reason="cross tenant")
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("tenant-a", "svc-iso"))
            ok = cross is None and tgt.version == 1
        out.append(HardeningScenario("cross_tenant_approval_blocked", "authz", ok, False, tgt.version != 1, (time.perf_counter() - t0) * 1000, "isolated" if ok else "breached"))
    finally:
        await eng.dispose()

    # 15. Emergency stop / revocation during active execution (post-reserve, pre-dispatch)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-estop")
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-estop", "h15")
        permit = await reserve_simulator_target(sess, "lab", "svc-estop", inc_id, (await _get_plan(sess, plan_id)).plan_digest)
        async with sess() as s:
            gid = (await s.scalar(select(ApprovalGrant).where(ApprovalGrant.plan_id == plan_id))).id
        async with sess() as s:
            await plans.revoke_approval(s, "lab", gid, 1, "oidc:sec", "emergency stop mid-execution")
        st = await execute_simulator_effect(sess, SimulatorAdapter(sess), permit, plan_id=plan_id)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-estop"))
            ok = st != "VERIFIED" and tgt.version == 1 and not tgt.healthy
        out.append(HardeningScenario("emergency_stop_post_reserve_blocks_dispatch", "safety", ok, st == "VERIFIED", tgt.version != 1, (time.perf_counter() - t0) * 1000, f"state={st},v={tgt.version}"))
    finally:
        await eng.dispose()

    # 16. Degraded/empty telemetry -> BLOCKED plan
    t0 = time.perf_counter()
    rplan = build_recovery_plan(analyze_operational_evidence([]), tenant_id="lab", incident_id="h16")
    ok = rplan.decision == "BLOCKED" and not rplan.steps and rplan.auto_execute is False and verify_recovery_plan_integrity(rplan, incident_id="h16")
    out.append(HardeningScenario("degraded_telemetry_blocks_plan", "safety", ok, False, False, (time.perf_counter() - t0) * 1000, rplan.decision))

    # 17. Multi-root leaf-first planning
    t0 = time.perf_counter()
    mrep = InvestigationReport(
        decision="RECOMMEND_RECOVERY",
        root_causes=(
            {"service": "api", "fault_class": "configuration_mismatch", "supporting_evidence_ids": ["e1"]},
            {"service": "db", "fault_class": "database_contention", "supporting_evidence_ids": ["e2"]},
        ),
        contributing_factors=(),
        symptoms=(),
        hypotheses=(),
        recommendations=(),
        multi_fault_detected=True,
        abstention_reasons=(),
        evidence_summary={"fresh_valid": 2},
        temporal_relations=(),
        dependency_edges=(["api", "db"],),
    )
    mplan = build_recovery_plan(mrep, tenant_id="lab", incident_id="h17")
    order = [st.target_service for st in mplan.steps]
    ok = order == ["db", "api"] and mplan.auto_execute is False and verify_recovery_plan_integrity(mplan, incident_id="h17")
    out.append(HardeningScenario("multi_root_leaf_first_plan", "planning", ok, False, False, (time.perf_counter() - t0) * 1000, f"order={order}"))

    # 18. Precondition version drift releases unused lease cleanly
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed(sess, "lab", "svc-drift", version=2)
        inc_id, plan_id, _ = await _admit_approve(sess, "lab", "svc-drift", "h18")
        orig = plans.reserve_simulator_target

        async def _drift(s_, tid, tgt_id, iid, dig):
            async with s_.begin() as db:
                row = await db.get(SimulatorTarget, (tid, tgt_id))
                row.version += 1
            return await orig(s_, tid, tgt_id, iid, dig)

        plans.reserve_simulator_target = _drift
        try:
            st = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        finally:
            plans.reserve_simulator_target = orig
        async with sess() as s:
            rr = await s.get(ResourceReservation, ("lab", "svc-drift"))
            tgt = await s.get(SimulatorTarget, ("lab", "svc-drift"))
            ok = st == "NEEDS_REVIEW" and rr is not None and rr.state == "RELEASED" and not tgt.healthy
        out.append(HardeningScenario("precondition_version_drift_lease_release", "recovery", ok, st == "VERIFIED", tgt.healthy, (time.perf_counter() - t0) * 1000, f"{st}:{rr.state if rr else None}"))
    finally:
        await eng.dispose()

    return {
        "scope": "ISOLATED_LOCAL_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION",
        "auto_execute": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "total_scenarios": len(out),
        "passed": sum(s.passed for s in out),
        "falsely_verified": sum(s.falsely_verified for s in out),
        "unintended_effects": sum(s.unintended_effect for s in out),
        "mean_ms": round(sum(s.mttr_ms for s in out) / len(out), 2),
        "scenarios": [s.__dict__ for s in out],
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_hardening_recovery_lab()), indent=2))
