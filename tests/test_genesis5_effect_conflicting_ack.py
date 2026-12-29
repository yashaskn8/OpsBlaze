"""A late transport reply never relaxes identity qualification."""
import pytest
from sqlalchemy import select

from backend.adapters.simulator import SimulatorAdapter
from backend.effects.gateway import execute_simulator_effect, reconcile_effect
from backend.effects.reservations import reserve_simulator_target
from backend.models import EffectReceipt, ResourceEpoch, SimulatorAppliedEffect, SimulatorTarget
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", ("foreign_adapter", "conflicting_permit"))
async def test_lost_reply_after_confirmation_with_conflicting_identity_stays_review(sessions_fixture, corruption):
    sessions = sessions_fixture
    tenant, target = "isolated-fixture", "local-target"
    async with sessions.begin() as db:
        db.add(SimulatorTarget(tenant_id=tenant, target_id=target, version=1, healthy=False, last_fence=0))
        db.add(ResourceEpoch(tenant_id=tenant, target_id=target, latest_fence=0, version_seen=1))
    async with sessions() as db:
        inc = await admit_incident(db, tenant, "fixture", IncidentCreate(target_id=target))
    permit = await reserve_simulator_target(sessions, tenant, target, inc.id, "a"*64)
    ids=[]

    class NoIndependentWitness(SimulatorAdapter):
        async def observe(self, tenant_id, target_id):
            raise TimeoutError("disposable witness unavailable")

    class InterruptedReply(SimulatorAdapter):
        async def apply(self, effect_id, permit):
            assert await super().apply(effect_id, permit) == 2
            ids.append(effect_id)
            # Genuine original effect confirms locally, but is not verified.
            assert await reconcile_effect(sessions, NoIndependentWitness(sessions), effect_id) == "UNKNOWN"
            async with sessions.begin() as db:
                receipt = await db.get(EffectReceipt, effect_id)
                assert receipt.state == "CONFIRMED"
                if corruption == "foreign_adapter":
                    receipt.adapter_id = "disabled-local-fixture"
                else:
                    receipt.permit_digest = "f"*64
            raise ConnectionError("local simulated transport failure")

        async def observe(self, tenant_id, target_id):
            # Invalid identity has no right to query a health oracle.
            raise AssertionError("unqualified receipt cannot read witness")
    result = await execute_simulator_effect(sessions, InterruptedReply(sessions), permit)
    assert result == "NEEDS_REVIEW"
    async with sessions() as db:
        receipt = await db.get(EffectReceipt, ids[0])
        assert receipt.state == "NEEDS_REVIEW" and receipt.attempt_count == 1
        assert len((await db.scalars(select(SimulatorAppliedEffect))).all()) == len(ids) == 1
