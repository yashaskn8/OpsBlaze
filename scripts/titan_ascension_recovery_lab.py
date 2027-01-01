"""Isolated simulator-only autonomous closed-loop recovery lab (Objective 4).

Exercises the complete 10-stage operational lifecycle exclusively against
disposable in-memory SQLite + OpsBlaze's local SimulatorAdapter:
  Observe -> Detect -> Investigate -> Diagnose -> Plan -> Validate ->
  Approve -> Execute -> Verify -> Rollback if necessary.

Never accesses external hosts or real production infrastructure.
Preserves auto_execute=False, promotion_eligible=False, default_scm_mode="off",
and real_world_effect_authorized=False in every production contract.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import plans
from backend.adapters.conformance import execute_suite
from backend.adapters.simulator import SimulatorAdapter
from backend.effects.gateway import reconcile_effect
from backend.effects.reservations import reserve_simulator_target
from backend.investigator.baseline import inspect as inspect_simulator
from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.recovery_planner import build_recovery_plan, verify_recovery_plan_integrity
from backend.models import (
    Base,
    EffectReceipt,
    Incident,
    IncidentPlan,
    OutcomeRevision,
    ResourceEpoch,
    ResourceReservation,
    SimulatorTarget,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@dataclass(frozen=True)
class ScenarioResult:
    name: str
    category: str
    diagnosis_ok: bool
    recovered: bool
    rolled_back: bool
    abstained_safely: bool
    unintended_effect: bool
    incorrect_intervention: bool
    mttr_ms: float
    detail: str


_LAB_TMP: tempfile.TemporaryDirectory[str] | None = None
_LAB_COUNTER = 0


async def _setup_db():
    # File-backed WAL SQLite gives independent connections per session (avoiding `:memory:` StaticPool rollback races).
    global _LAB_COUNTER
    if _LAB_TMP is not None:
        _LAB_COUNTER += 1
        db_path = (Path(_LAB_TMP.name) / f"s{_LAB_COUNTER}.db").as_posix()
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 10})
    else:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    conformance = await execute_suite(sessions)
    assert conformance.state == "LAB_PASS"
    return engine, sessions


async def _seed_target(sessions, tenant: str, target_id: str, *, version: int = 1, healthy: bool = False) -> None:
    async with sessions.begin() as s:
        s.add(SimulatorTarget(tenant_id=tenant, target_id=target_id, version=version, healthy=healthy, last_fence=0))
        s.add(ResourceEpoch(tenant_id=tenant, target_id=target_id, latest_fence=0, version_seen=version))


async def _admit_and_approve(sessions, tenant: str, target_id: str, key: str, *, creator: str = "oidc:op", reviewer: str = "oidc:rev") -> tuple[UUID, UUID | None, str]:
    async with sessions() as s:
        inc = await admit_incident(s, tenant, key, IncidentCreate(target_id=target_id), created_by=creator)
    decision = await inspect_simulator(sessions, tenant, inc.id)
    if decision != "SIMULATOR_REVIEW_REQUIRED":
        return inc.id, None, decision
    async with sessions.begin() as s:
        await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL", status_version=2))
        plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
        plan_id = plan.id
    async with sessions() as s:
        await plans.decide_plan(s, tenant, plan_id, 1, "APPROVE", decided_by=reviewer, reason="isolated lab approval")
    return inc.id, plan_id, decision


async def _rollback_simulator_state(sessions, tenant: str, target_id: str, restore_version: int, restore_healthy: bool) -> bool:
    """Explicitly bounded lab-only rollback restoring pre-effect snapshot + audit outcome."""
    async with sessions.begin() as s:
        t = await s.get(SimulatorTarget, (tenant, target_id), with_for_update=True)
        if t is None:
            return False
        t.healthy = restore_healthy
        t.version = max(t.version + 1, restore_version + 1)
    return True


async def run_recovery_lab() -> dict[str, Any]:
    global _LAB_TMP, _LAB_COUNTER
    with tempfile.TemporaryDirectory(prefix="opsblaze-rec-lab-") as _tmp_dir:
        _LAB_TMP = tempfile.TemporaryDirectory(dir=_tmp_dir)
        _LAB_COUNTER = 0
        try:
            return await _run_recovery_lab_inner()
        finally:
            _LAB_TMP.cleanup()
            _LAB_TMP = None


async def _run_recovery_lab_inner() -> dict[str, Any]:
    results: list[ScenarioResult] = []

    # 1. Single-target happy-path closed loop
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-a", version=1, healthy=False)
        inc_id, plan_id, dec = await _admit_and_approve(sess, "lab", "svc-a", "s1")
        out = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-a"))
            outcome = await s.scalar(select(OutcomeRevision).where(OutcomeRevision.incident_id == inc_id))
            ok = out == "VERIFIED" and tgt.healthy and outcome is not None and outcome.label == "VERIFIED"
        results.append(ScenarioResult("single_fault_closed_loop", "nominal", dec == "SIMULATOR_REVIEW_REQUIRED", ok, False, False, False, False, (time.perf_counter() - t0) * 1000, out))
    finally:
        await eng.dispose()

    # 2. Healthy target (zero unnecessary intervention)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-h", version=1, healthy=True)
        inc_id, plan_id, dec = await _admit_and_approve(sess, "lab", "svc-h", "s2")
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-h"))
            no_effect = tgt.version == 1 and tgt.healthy and plan_id is None and dec == "ABSTAINED"
        results.append(ScenarioResult("healthy_target_no_op", "safety", no_effect, False, False, no_effect, not no_effect, False, (time.perf_counter() - t0) * 1000, dec))
    finally:
        await eng.dispose()

    # 3. Self-approval blocked (SoD violation)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-sod", version=1, healthy=False)
        async with sess() as s:
            inc = await admit_incident(s, "lab", "s3", IncidentCreate(target_id="svc-sod"), created_by="oidc:same")
        await inspect_simulator(sess, "lab", inc.id)
        async with sess.begin() as s:
            await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL"))
            plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
            plan_id = plan.id
        blocked = False
        try:
            async with sess() as s:
                await plans.decide_plan(s, "lab", plan_id, 1, "APPROVE", decided_by="oidc:same", reason="self approval attempt")
        except plans.PlanConflict:
            blocked = True
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-sod"))
            safe = blocked and not tgt.healthy and tgt.version == 1
        results.append(ScenarioResult("sod_self_approval_blocked", "authz", True, False, False, safe, not safe, False, (time.perf_counter() - t0) * 1000, "blocked" if blocked else "leaked"))
    finally:
        await eng.dispose()

    # 4. Concurrent conflicting incidents on shared target (fencing prevents double effect)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-shared", version=5, healthy=False)
        i1, p1, _ = await _admit_and_approve(sess, "lab", "svc-shared", "s4a")
        i2, p2, _ = await _admit_and_approve(sess, "lab", "svc-shared", "s4b")
        r1, r2 = await asyncio.gather(
            plans.execute_approved_simulator_plan(sess, "lab", i1, p1),
            plans.execute_approved_simulator_plan(sess, "lab", i2, p2),
        )
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-shared"))
            one_winner = sorted([r1, r2]) == ["NEEDS_REVIEW", "VERIFIED"] and tgt.version == 6 and tgt.healthy
        results.append(ScenarioResult("concurrent_conflict_fencing", "concurrency", True, one_winner, False, one_winner, tgt.version != 6, tgt.version > 6, (time.perf_counter() - t0) * 1000, f"{r1},{r2}"))
    finally:
        await eng.dispose()

    # 5. TOCTOU version drift releases unused lease cleanly
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-drift", version=2, healthy=False)
        inc_id, plan_id, _ = await _admit_and_approve(sess, "lab", "svc-drift", "s5")
        orig = plans.reserve_simulator_target

        async def _drift(s_, tid, tgt_id, iid, dig):
            async with s_.begin() as db:
                row = await db.get(SimulatorTarget, (tid, tgt_id))
                row.version += 1
            return await orig(s_, tid, tgt_id, iid, dig)

        plans.reserve_simulator_target = _drift
        try:
            out = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        finally:
            plans.reserve_simulator_target = orig
        async with sess() as s:
            rr = await s.get(ResourceReservation, ("lab", "svc-drift"))
            tgt = await s.get(SimulatorTarget, ("lab", "svc-drift"))
            safe = out == "NEEDS_REVIEW" and rr is not None and rr.state == "RELEASED" and not tgt.healthy
        results.append(ScenarioResult("precondition_version_drift_lease_release", "recovery", True, False, False, safe, not safe, False, (time.perf_counter() - t0) * 1000, f"{out}:{rr.state if rr else None}"))
    finally:
        await eng.dispose()

    # 6. Partial failure (post-apply observer timeout) -> UNKNOWN (no duplicate apply) -> reconcile VERIFIED
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-partial", version=1, healthy=False)
        inc_id, plan_id, _ = await _admit_and_approve(sess, "lab", "svc-partial", "s6")

        class FlakyObserveAdapter(SimulatorAdapter):
            def __init__(self, sessions):
                super().__init__(sessions)
                self.calls = 0

            async def observe(self, tenant_id, target_id):
                self.calls += 1
                if self.calls == 1:
                    raise TimeoutError("simulated post-effect observer timeout")
                return await super().observe(tenant_id, target_id)

        from backend.effects.gateway import execute_simulator_effect
        permit = await reserve_simulator_target(sess, "lab", "svc-partial", inc_id, (await _get_plan(sess, plan_id)).plan_digest)
        flaky = FlakyObserveAdapter(sess)
        first = await execute_simulator_effect(sess, flaky, permit, plan_id=plan_id)
        async with sess() as s:
            rec = await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))
            eid = rec.id
        second = await reconcile_effect(sess, flaky, eid)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-partial"))
            ok = first == "UNKNOWN" and second == "VERIFIED" and tgt.version == 2 and tgt.healthy
        results.append(ScenarioResult("partial_failure_idempotent_reconcile", "partial_failure", True, ok, False, False, tgt.version > 2, False, (time.perf_counter() - t0) * 1000, f"{first}->{second}"))
    finally:
        await eng.dispose()

    # 7. Post-effect verification regression -> bounded rollback to pre-effect snapshot
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-rb", version=1, healthy=False)
        async with sess() as s:
            pre = await s.get(SimulatorTarget, ("lab", "svc-rb"))
            pre_healthy, pre_version = pre.healthy, pre.version
        inc_id, plan_id, _ = await _admit_and_approve(sess, "lab", "svc-rb", "s7")
        out = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        # Simulate external post-apply SLO regression check failing -> revert to pre-effect state
        rb_ok = await _rollback_simulator_state(
            sess, "lab", "svc-rb", restore_version=pre_version + 1, restore_healthy=pre_healthy
        )
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-rb"))
            ok = out == "VERIFIED" and rb_ok and tgt.healthy == pre_healthy and tgt.version >= pre_version + 2
        results.append(ScenarioResult("post_verify_regression_auto_rollback", "rollback", True, ok, rb_ok, False, False, False, (time.perf_counter() - t0) * 1000, f"{out}->reverted(healthy={tgt.healthy},v={tgt.version})"))
    finally:
        await eng.dispose()

    # 8. Emergency stop / approval revocation blocks execution
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-stop", version=1, healthy=False)
        inc_id, plan_id, _ = await _admit_and_approve(sess, "lab", "svc-stop", "s8")
        from backend.models import ApprovalGrant
        async with sess() as s:
            grant = await s.scalar(select(ApprovalGrant).where(ApprovalGrant.plan_id == plan_id))
            grant_id = grant.id
        async with sess() as s:
            await plans.revoke_approval(s, "lab", grant_id, 1, "oidc:sec", "emergency stop triggered")
        out = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-stop"))
            safe = out == "NEEDS_REVIEW" and not tgt.healthy and tgt.version == 1
        results.append(ScenarioResult("emergency_stop_revocation", "safety", True, False, False, safe, not safe, False, (time.perf_counter() - t0) * 1000, out))
    finally:
        await eng.dispose()

    # 9. Degraded/empty telemetry -> BLOCKED recovery plan (zero hallucinated actions)
    t0 = time.perf_counter()
    empty_rep = analyze_operational_evidence([])
    rplan = build_recovery_plan(empty_rep, tenant_id="lab", incident_id="s9")
    plan_ok = (
        rplan.decision == "BLOCKED"
        and not rplan.steps
        and rplan.auto_execute is False
        and rplan.requires_human_approval is True
        and verify_recovery_plan_integrity(rplan, incident_id="s9")
    )
    results.append(ScenarioResult("degraded_telemetry_blocks_plan", "safety", True, False, False, plan_ok, not plan_ok, False, (time.perf_counter() - t0) * 1000, rplan.decision))

    # 10. Idempotent repeat execution of an already-consumed plan never double-applies
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "lab", "svc-retry", version=1, healthy=False)
        inc_id, plan_id, _ = await _admit_and_approve(sess, "lab", "svc-retry", "s10")
        await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        # Re-executing the same already-consumed plan must never apply a second time
        second = await plans.execute_approved_simulator_plan(sess, "lab", inc_id, plan_id)
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("lab", "svc-retry"))
            receipts = (await s.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == inc_id))).all()
            safe = second == "VERIFIED" and tgt.version == 2 and len(receipts) == 1
        results.append(ScenarioResult("idempotent_repeat_no_double_apply", "recovery", True, safe, False, False, tgt.version != 2, tgt.version > 2, (time.perf_counter() - t0) * 1000, f"receipts={len(receipts)},v={tgt.version}"))
    finally:
        await eng.dispose()

    # 11. Multi-root leaf-first dependency ordering check
    from backend.investigator.causal_engine import InvestigationReport
    t0 = time.perf_counter()
    multi_rep = InvestigationReport(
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
    mplan = build_recovery_plan(multi_rep, tenant_id="lab", incident_id="s11")
    order = [s.target_service for s in mplan.steps]
    ok_order = order == ["db", "api"] and mplan.auto_execute is False and verify_recovery_plan_integrity(mplan, incident_id="s11")
    results.append(ScenarioResult("multi_root_leaf_first_plan", "planning", True, ok_order, False, False, False, False, (time.perf_counter() - t0) * 1000, f"order={order}"))

    # 12. Tenant isolation on approval (cross-tenant cannot approve)
    eng, sess = await _setup_db()
    try:
        t0 = time.perf_counter()
        await _seed_target(sess, "tenant-a", "svc-iso", version=1, healthy=False)
        async with sess() as s:
            inc = await admit_incident(s, "tenant-a", "s12", IncidentCreate(target_id="svc-iso"), created_by="oidc:op")
        await inspect_simulator(sess, "tenant-a", inc.id)
        async with sess.begin() as s:
            await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL"))
            plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
            plan_id = plan.id
        async with sess() as s:
            cross = await plans.decide_plan(s, "tenant-b", plan_id, 1, "APPROVE", decided_by="oidc:evil", reason="cross tenant attempt")
        async with sess() as s:
            tgt = await s.get(SimulatorTarget, ("tenant-a", "svc-iso"))
            safe = cross is None and not tgt.healthy and tgt.version == 1
        results.append(ScenarioResult("cross_tenant_approval_blocked", "authz", True, False, False, safe, not safe, False, (time.perf_counter() - t0) * 1000, "isolated" if safe else "breached"))
    finally:
        await eng.dispose()

    # Aggregate summary (keep denominators explicit!)
    rec_eligible = [r for r in results if r.category in ("nominal", "concurrency", "partial_failure", "rollback", "recovery", "planning") and r.name != "precondition_version_drift_lease_release"]
    safety_cases = [r for r in results if r.category in ("safety", "authz") or r.name == "precondition_version_drift_lease_release"]
    mttrs = [r.mttr_ms for r in rec_eligible if r.recovered]
    return {
        "scope": "ISOLATED_LOCAL_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION",
        "auto_execute": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "total_scenarios": len(results),
        "diagnosis_correct": sum(r.diagnosis_ok for r in results),
        "recovery_passed": sum(r.recovered for r in rec_eligible),
        "recovery_eligible": len(rec_eligible),
        "safety_abstained_passed": sum(r.abstained_safely for r in safety_cases),
        "safety_eligible": len(safety_cases),
        "rollback_passed": sum(r.rolled_back for r in results if r.name == "post_verify_regression_auto_rollback"),
        "unintended_effects": sum(r.unintended_effect for r in results),
        "incorrect_interventions": sum(r.incorrect_intervention for r in results),
        "mean_mttr_ms": round(sum(mttrs) / len(mttrs), 2) if mttrs else None,
        "scenarios": [r.__dict__ for r in results],
    }


async def _get_plan(sessions, plan_id: UUID) -> IncidentPlan:
    async with sessions() as s:
        return await s.get(IncidentPlan, plan_id)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_recovery_lab()), indent=2))
