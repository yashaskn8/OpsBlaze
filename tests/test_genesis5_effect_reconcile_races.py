"""Local-only simulator race regressions: no external effects or endpoints."""
import asyncio

import pytest
from sqlalchemy import select

from backend.adapters.simulator import SimulatorAdapter
from backend.effects.gateway import execute_simulator_effect, reconcile_effect
from backend.effects.reservations import reserve_simulator_target
from backend.models import EffectReceipt, ResourceEpoch, SimulatorAppliedEffect, SimulatorTarget
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.fixture
async def isolated_effect_lab(sessions_fixture):
    sessions = sessions_fixture
    async with sessions.begin() as db:
        db.add(SimulatorTarget(tenant_id="local-test", target_id="fixture-target", version=1,
                               healthy=False, last_fence=0))
        db.add(ResourceEpoch(tenant_id="local-test", target_id="fixture-target", latest_fence=0, version_seen=1))
    async with sessions() as db:
        row = await admit_incident(db, "local-test", "fixture-request", IncidentCreate(target_id="fixture-target"))
    permit = await reserve_simulator_target(sessions, "local-test", "fixture-target", row.id, "a"*64)
    return sessions, permit


@pytest.mark.asyncio
@pytest.mark.parametrize("late_error", (TimeoutError, ConnectionError))
async def test_lost_reply_after_status_reconciler_has_verified(isolated_effect_lab, late_error):
    sessions, permit = isolated_effect_lab
    applied = asyncio.Event()
    reconciled = asyncio.Event()
    ids = []
    adapter = SimulatorAdapter(sessions)
    class InterruptedReply(SimulatorAdapter):
        async def apply(self, effect_id, permit):
            # Genuine local disposable simulated commit, then the acknowledgment
            # stalls while an independently scheduled read-only reconciliation.
            result = await super().apply(effect_id, permit)
            assert result == 2
            ids.append(effect_id)
            applied.set()
            await reconciled.wait()
            raise late_error("local simulated late/lost reply")
    async def background():
        await applied.wait()
        try:
            assert await reconcile_effect(sessions, adapter, ids[0]) == "VERIFIED"
        finally:
            reconciled.set()
    job = asyncio.create_task(background())
    try:
        out = await asyncio.wait_for(execute_simulator_effect(sessions, InterruptedReply(sessions), permit), 4)
        assert out == "VERIFIED"
        await job
    finally:
        if not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
    async with sessions() as db:
        rows = (await db.scalars(select(EffectReceipt))).all()
        effects = (await db.scalars(select(SimulatorAppliedEffect))).all()
        assert len(rows) == len(effects) == len(ids) == 1
        assert rows[0].state == "VERIFIED" and rows[0].attempt_count == 1
        assert rows[0].observed_version == effects[0].observed_version == 2
    assert await adapter.observe("local-test", "fixture-target") == (2, True)


@pytest.mark.asyncio
async def test_lost_reply_after_concurrent_confirmation_but_oracle_unavailable(isolated_effect_lab):
    sessions, permit = isolated_effect_lab
    ids = []

    class UnavailableWitness(SimulatorAdapter):
        async def observe(self, tenant_id, target_id):
            raise ConnectionError("local simulated independent witness unavailable")

    class InterruptedReply(UnavailableWitness):
        async def apply(self, effect_id, permit):
            ids.append(effect_id)
            assert await super().apply(effect_id, permit) == 2
            # Reconcile the committed simulator effect's identity, but retain
            # CONFIRMED rather than claiming verification with missing witness.
            assert await reconcile_effect(sessions, UnavailableWitness(sessions), effect_id) == "UNKNOWN"
            raise TimeoutError("local simulated late reply")

    assert await execute_simulator_effect(sessions, InterruptedReply(sessions), permit) == "UNKNOWN"
    async with sessions() as db:
        row = await db.get(EffectReceipt, ids[0])
        assert row.state == "CONFIRMED" and row.attempt_count == 1 and row.observed_version == 2
        assert len((await db.scalars(select(SimulatorAppliedEffect))).all()) == 1
    assert await reconcile_effect(sessions, SimulatorAdapter(sessions), ids[0]) == "VERIFIED"
    assert len(ids) == 1
