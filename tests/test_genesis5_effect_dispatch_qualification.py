"""Local simulator-only qualification revoked during the precheck/dispatch gap."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from backend import plans
from backend.adapters.conformance import current_simulator_is_conformant, execute_suite
from backend.effects.reservations import reserve_simulator_target
from backend.investigator.baseline import inspect
from backend.models import (AdapterConformanceRun, ApprovalGrant, EffectReceipt, Incident,
                            IncidentPlan, ResourceEpoch, ResourceReservation, SimulatorAppliedEffect,
                            SimulatorTarget)
from backend.schemas import IncidentCreate
from backend.services import admit_incident

TENANT = "local-qualification-fixture"
TARGET = "local-fixture-target"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ("failed", "expired", "missing"))
async def test_dispatch_rechecks_current_qualification_after_reservation(sessions_fixture, monkeypatch, change):
    sessions = sessions_fixture
    async with sessions.begin() as db:
        db.add(SimulatorTarget(tenant_id=TENANT, target_id=TARGET, version=1, healthy=False, last_fence=0))
        db.add(ResourceEpoch(tenant_id=TENANT, target_id=TARGET, latest_fence=0, version_seen=1))
    async with sessions() as db:
        inc = await admit_incident(db, TENANT, "qualification-local", IncidentCreate(target_id=TARGET),
                                   created_by="oidc:local-fixture-operator")
    original = await execute_suite(sessions)
    assert original.state == "LAB_PASS"
    assert await inspect(sessions, TENANT, inc.id) == "SIMULATOR_REVIEW_REQUIRED"
    async with sessions.begin() as db:
        await db.execute(update(Incident).where(Incident.id == inc.id)
                         .values(status_projection="AWAITING_APPROVAL", status_version=2))
        plan = await db.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
        plan_id = plan.id
    async with sessions() as db:
        await plans.decide_plan(db, TENANT, plan_id, 1, "APPROVE", decided_by="oidc:local-fixture-reviewer")
    called = []
    async def qualification_changes_after_precheck(*args, **kwargs):
        # The original authoritative check was genuinely passed. A new
        # qualification failure or age limit is visible before SENT.
        async with sessions() as db:
            assert await current_simulator_is_conformant(db)
        permit = await reserve_simulator_target(*args, **kwargs)
        called.append(permit.fence)
        async with sessions.begin() as db:
            record = await db.get(AdapterConformanceRun, original.id)
            if change == "failed":
                record.state = "LAB_FAIL"
            elif change == "expired":
                record.created_at = datetime.now(UTC) - timedelta(days=8)
            else:
                await db.delete(record)
        async with sessions() as db:
            assert not await current_simulator_is_conformant(db)
        return permit
    monkeypatch.setattr(plans, "reserve_simulator_target", qualification_changes_after_precheck)
    result = await plans.execute_approved_simulator_plan(sessions, TENANT, inc.id, plan_id)
    assert called and result == "NEEDS_REVIEW"
    async with sessions() as db:
        target = await db.get(SimulatorTarget, (TENANT, TARGET))
        grant = await db.scalar(select(ApprovalGrant).where(ApprovalGrant.plan_id == plan_id))
        receipt = await db.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc.id))
        reservation = await db.get(ResourceReservation, (TENANT, TARGET))
        apps = (await db.scalars(select(SimulatorAppliedEffect).where(SimulatorAppliedEffect.tenant_id == TENANT))).all()
        assert target.version == 1 and target.healthy is False and not apps
        assert grant.state == "APPROVED" and grant.consumed_at is None
        assert receipt.state == "NEEDS_REVIEW" and receipt.attempt_count == 0
        assert reservation.state == "RELEASED"
