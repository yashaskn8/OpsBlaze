"""Direct local receipt consistency controls; no mutating adapter is invoked."""
import pytest
from sqlalchemy import func, select

from backend.adapters.simulator import SimulatorAdapter
from backend.effects.gateway import EffectConflict, prepare_receipt, reconcile_effect, set_state
from backend.effects.reservations import reserve_simulator_target
from backend.models import EffectReceipt, ResourceEpoch, SimulatorAppliedEffect, SimulatorTarget
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.fixture
async def lab(sessions_fixture):
    async with sessions_fixture() as s, s.begin():
        s.add(SimulatorTarget(tenant_id="lab",target_id="checkout",version=1,healthy=False,last_fence=0))
        s.add(ResourceEpoch(tenant_id="lab",target_id="checkout",latest_fence=0,version_seen=1))
    async with sessions_fixture() as s:
        inc=await admit_incident(s,"lab","receipt-shape",IncidentCreate(target_id="checkout"))
    permit=await reserve_simulator_target(sessions_fixture,"lab","checkout",inc.id,"f"*64)
    receipt=await prepare_receipt(sessions_fixture,permit)
    return sessions_fixture,permit,receipt


async def _seed(sessions,eid,**fields):
    async with sessions() as s,s.begin():
        row=await s.get(EffectReceipt,eid)
        for key,value in fields.items():
            setattr(row,key,value)


async def _read(sessions,eid):
    async with sessions() as s:
        r=await s.get(EffectReceipt,eid)
        count=await s.scalar(select(func.count()).select_from(SimulatorAppliedEffect))
        assert count==0  # every control is a persisted local state test only
        return r.state,r.attempt_count,r.observed_version,r.permit_digest


@pytest.mark.parametrize("fields,next_state,kw", [
    ({"attempt_count":1},"SENT",{}),
    ({"attempt_count":-1},"SENT",{}),
    ({"observed_version":2},"SENT",{}),
    ({"state":"SENT","attempt_count":0},"CONFIRMED",{"observed_version":2}),
    ({"state":"UNKNOWN","attempt_count":2},"CONFIRMED",{"observed_version":2}),
    ({"state":"CONFIRMED","attempt_count":0,"observed_version":2},"VERIFIED",{}),
    ({"state":"CONFIRMED","attempt_count":1,"observed_version":2},"VERIFIED",{"observed_version":99}),
    ({"state":"CONFIRMED","attempt_count":1,"observed_version":2},"VERIFIED",{"observed_version":True}),
    ({"state":"CONFIRMED","attempt_count":1,"observed_version":99},"CONFIRMED",{"observed_version":2}),
    ({"state":"VERIFIED","attempt_count":1,"observed_version":2,"permit_digest":None},"VERIFIED",{}),
    ({"state":"VERIFIED","attempt_count":2,"observed_version":2},"VERIFIED",{}),
    ({"state":"SENT","attempt_count":1},"UNKNOWN",{"observed_version":2}),
])
async def test_contradictory_effect_state_or_new_version_never_affirmed(lab,fields,next_state,kw):
    sessions,_permit,eid=lab
    await _seed(sessions,eid,**fields)
    before=await _read(sessions,eid)
    with pytest.raises(EffectConflict):
        await set_state(sessions,eid,next_state,**kw)
    assert await _read(sessions,eid)==before


class NoIOAdapter(SimulatorAdapter):
    async def query_effect(self,*args,**kwargs):
        raise AssertionError("malformed receipt cannot query status")
    async def observe(self,*args,**kwargs):
        raise AssertionError("malformed receipt cannot observe target")
    async def apply(self,*args,**kwargs):
        raise AssertionError("these controls never dispatch")


@pytest.mark.parametrize("fields",[
    {"attempt_count":1},
    {"observed_version":2},
    {"permit_digest":None},
    {"state":"SENT","attempt_count":1,"observed_version":99},
])
async def test_malformed_active_receipt_cannot_trigger_status_query(lab,fields):
    sessions,_permit,eid=lab
    await _seed(sessions,eid,**fields)
    before=await _read(sessions,eid)
    assert await reconcile_effect(sessions,NoIOAdapter(sessions),eid)=="NEEDS_REVIEW"
    after=await _read(sessions,eid)
    assert after[0]=="NEEDS_REVIEW" and after[1:]==before[1:]


async def test_valid_direct_transition_and_equal_confirmation_stay_idempotent(lab):
    sessions,permit,eid=lab
    version=permit.expected_version+1
    await set_state(sessions,eid,"SENT")
    await set_state(sessions,eid,"CONFIRMED",observed_version=version)
    await set_state(sessions,eid,"CONFIRMED",observed_version=version)
    await set_state(sessions,eid,"VERIFIED")
    await set_state(sessions,eid,"VERIFIED")
    state,attempts,observed,_=await _read(sessions,eid)
    assert (state,attempts,observed)==("VERIFIED",1,version)
