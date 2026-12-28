"""Recheck actual operational reservation age while holding its owning transaction."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select

from backend.models import Evidence, ProbeCall
from backend.probes import operational_gateway as gateway
from test_operational_config_snapshot import _incident


async def _reserve_row(sessions,ident,created_at):
    key=uuid4()
    async with sessions() as s,s.begin():
        s.add(ProbeCall(id=key,incident_id=ident,step_no=1,catalog_id="ops.dependencies",
                        outcome="RESERVED",created_at=created_at))
    return key


async def test_fresh_locked_reservation_cannot_be_terminalized(sessions_fixture):
    tenant="fresh-"+uuid4().hex[:8]; ident=await _incident(sessions_fixture,tenant)
    call=await _reserve_row(sessions_fixture,ident,datetime.now(UTC))
    assert not await gateway._terminalize_abandoned(sessions_fixture,tenant,ident,call)
    async with sessions_fixture() as s:
        row=await s.get(ProbeCall,call)
        assert row.outcome=="RESERVED" and row.evidence_id is None
        assert await s.scalar(select(func.count()).select_from(Evidence))==0


async def test_actual_stale_locked_reservation_is_terminalized_once(sessions_fixture):
    tenant="stale-"+uuid4().hex[:8]; ident=await _incident(sessions_fixture,tenant)
    call=await _reserve_row(sessions_fixture,ident,datetime.now(UTC)-timedelta(seconds=30))
    assert await gateway._terminalize_abandoned(sessions_fixture,tenant,ident,call)
    assert not await gateway._terminalize_abandoned(sessions_fixture,tenant,ident,call)
    async with sessions_fixture() as s:
        row=await s.get(ProbeCall,call); ev=await s.get(Evidence,row.evidence_id)
        assert row.outcome=="UNAVAILABLE" and ev.validity=="INVALID"
        assert '"ABANDONED"' in ev.redacted_excerpt
        assert await s.scalar(select(func.count()).select_from(Evidence))==1


async def test_lease_revalidated_after_snapshot_before_locked_read(sessions_fixture,monkeypatch):
    tenant="race-"+uuid4().hex[:8]; ident=await _incident(sessions_fixture,tenant)
    now=datetime.now(UTC)
    call=await _reserve_row(sessions_fixture,ident,now-timedelta(seconds=30))
    old=gateway._terminalize_abandoned
    async def corrected_age(sessions,t,i,c,**kwargs):
        # Simulate an intervening persisted lease-clock repair after the
        # recovery's initial unlocked snapshot, before its locked operation.
        async with sessions() as s,s.begin():
            row=await s.get(ProbeCall,c);row.created_at=now
        return await old(sessions,t,i,c,**kwargs)
    monkeypatch.setattr(gateway,"_terminalize_abandoned",corrected_age)
    assert await gateway.recover_abandoned_reservations(sessions_fixture,tenant,ident,now=now,wait=False)==0
    async with sessions_fixture() as s:
        row=await s.get(ProbeCall,call)
        assert row.outcome=="RESERVED" and row.evidence_id is None
        assert await s.scalar(select(func.count()).select_from(Evidence))==0
