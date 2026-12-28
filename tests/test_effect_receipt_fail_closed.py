"""High-risk receipt boundary controls using the real disposable simulator and SQL store."""
import asyncio

import pytest
from sqlalchemy import func, select

from backend.adapters.simulator import EffectIdentityConflict, SimulatorAdapter
from backend.effects.gateway import EffectConflict, prepare_receipt, reconcile_effect, set_state
from backend.effects.reservations import reserve_simulator_target
from backend.models import EffectReceipt, ResourceEpoch, SimulatorAppliedEffect, SimulatorTarget
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.fixture
async def effect_lab(sessions_fixture):
    async with sessions_fixture() as session, session.begin():
        session.add(SimulatorTarget(tenant_id="lab", target_id="checkout", version=1, healthy=False, last_fence=0))
        session.add(ResourceEpoch(tenant_id="lab", target_id="checkout", latest_fence=0, version_seen=1))
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "lab", "receipt-fixture", IncidentCreate(target_id="checkout"))
    permit = await reserve_simulator_target(sessions_fixture, "lab", "checkout", incident.id, "a" * 64)
    effect_id = await prepare_receipt(sessions_fixture, permit)
    return sessions_fixture, permit, effect_id


class NeverQueryAdapter(SimulatorAdapter):
    async def query_effect(self, effect_id, **kwargs):
        raise AssertionError("invalid persisted identity must block simulator status call")

    async def observe(self, tenant_id, target_id):
        raise AssertionError("invalid persisted identity must block witness call")

    async def apply(self, effect_id, permit):
        raise AssertionError("status reconciliation may not dispatch")


async def _seed_state(sessions, permit, effect_id, state):
    if state == "PREPARED":
        return
    await set_state(sessions, effect_id, "SENT")
    version = await SimulatorAdapter(sessions).apply(effect_id, permit)
    if state == "UNKNOWN":
        await set_state(sessions, effect_id, "UNKNOWN")
    elif state == "CONFIRMED":
        await set_state(sessions, effect_id, "CONFIRMED", version)


@pytest.mark.parametrize("state", ["PREPARED", "SENT", "UNKNOWN", "CONFIRMED"])
async def test_foreign_receipt_reconciles_to_review_without_query_or_effect(effect_lab, state):
    sessions, permit, effect_id = effect_lab
    await _seed_state(sessions, permit, effect_id, state)
    async with sessions() as session, session.begin():
        receipt = await session.get(EffectReceipt, effect_id)
        receipt.adapter_id = "legacy-foreign-adapter"
        prior_count = receipt.attempt_count
        prior_effects = await session.scalar(select(func.count()).select_from(SimulatorAppliedEffect))
    assert await reconcile_effect(sessions, NeverQueryAdapter(sessions), effect_id) == "NEEDS_REVIEW"
    async with sessions() as session:
        receipt = await session.get(EffectReceipt, effect_id)
        assert receipt.state == "NEEDS_REVIEW" and receipt.adapter_id == "legacy-foreign-adapter"
        assert receipt.attempt_count == prior_count
        assert await session.scalar(select(func.count()).select_from(SimulatorAppliedEffect)) == prior_effects


@pytest.mark.parametrize(("prior_state", "next_state"), [("SENT", "CONFIRMED"), ("CONFIRMED", "VERIFIED")])
async def test_foreign_adapter_cannot_receive_affirmative_receipt_state(effect_lab, prior_state, next_state):
    sessions, permit, effect_id = effect_lab
    await _seed_state(sessions, permit, effect_id, prior_state)
    async with sessions() as session, session.begin():
        receipt = await session.get(EffectReceipt, effect_id)
        receipt.adapter_id = "legacy-foreign-adapter"
    with pytest.raises(EffectConflict, match="non-simulator"):
        await set_state(sessions, effect_id, next_state,
                        observed_version=permit.expected_version + 1 if next_state == "CONFIRMED" else None)
    async with sessions() as session:
        receipt = await session.get(EffectReceipt, effect_id)
        assert receipt.state == prior_state


async def test_unknown_persisted_receipt_state_is_review_not_recursive_retry(effect_lab):
    sessions, _permit, effect_id = effect_lab
    async with sessions() as session, session.begin():
        receipt = await session.get(EffectReceipt, effect_id)
        receipt.state = "UNRECOGNIZED"
    # Corrupt persisted enum cannot make progress through a legal transition.
    # Bound the diagnostic itself; there is no external service involved.
    assert await asyncio.wait_for(
        reconcile_effect(sessions, NeverQueryAdapter(sessions), effect_id), timeout=2,
    ) == "NEEDS_REVIEW"
    async with sessions() as session:
        receipt = await session.get(EffectReceipt, effect_id)
        assert receipt.state == "UNRECOGNIZED" and receipt.attempt_count == 0


@pytest.mark.parametrize("lookup", ["timed_out", "forgotten", "conflicting", "wrong_version", "witness_unavailable"])
async def test_confirmed_receipt_cannot_be_reverified_without_original_identity_and_witness(effect_lab, lookup):
    sessions, permit, effect_id = effect_lab
    await _seed_state(sessions, permit, effect_id, "CONFIRMED")

    class InterruptedWitness(SimulatorAdapter):
        async def query_effect(self, effect_id, **kwargs):
            if lookup == "timed_out":
                raise TimeoutError("disposable status lookup timed out")
            if lookup == "forgotten":
                return None
            if lookup == "conflicting":
                raise EffectIdentityConflict("disposable mismatched status identity")
            if lookup == "wrong_version":
                return permit.expected_version + 2
            return await super().query_effect(effect_id, **kwargs)

        async def observe(self, tenant_id, target_id):
            assert lookup == "witness_unavailable"
            raise ConnectionError("disposable witness unavailable")

        async def apply(self, effect_id, permit):
            raise AssertionError("confirmed status reconciliation may not reapply")

    expected = "NEEDS_REVIEW" if lookup in {"conflicting", "wrong_version"} else "UNKNOWN"
    assert await reconcile_effect(sessions, InterruptedWitness(sessions), effect_id) == expected
    async with sessions() as session:
        receipt = await session.get(EffectReceipt, effect_id)
        assert receipt.state == ("NEEDS_REVIEW" if expected == "NEEDS_REVIEW" else "CONFIRMED")
        assert receipt.attempt_count == 1
        assert await session.scalar(select(func.count()).select_from(SimulatorAppliedEffect)) == 1
    if expected == "UNKNOWN":
        assert await reconcile_effect(sessions, SimulatorAdapter(sessions), effect_id) == "VERIFIED"
