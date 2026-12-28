"""Local SQL reservation recovery must be scoped, bounded and preserve inconsistent evidence."""
import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.models import Evidence, Incident, ProbeCall
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_gateway import OPS_SOURCE_VERSION, recover_abandoned_reservations
from backend.schemas import IncidentCreate
from backend.services import admit_incident


async def _incident(sessions):
    async with sessions() as session:
        return (await admit_incident(session, "lab", "reservation-fixture", IncidentCreate(target_id="checkout"))).id


async def test_owned_operational_and_other_catalog_reservations_do_not_stall_cleanup(sessions_fixture):
    incident_id = await _incident(sessions_fixture)
    now = datetime.now(UTC)
    operational, simulator, live = uuid4(), uuid4(), uuid4()
    async with sessions_fixture() as session, session.begin():
        incident = await session.get(Incident, incident_id)
        incident.probe_used = 3
        for call_id, step, catalog, stamp in (
            (operational, 1, "ops.dependencies", now-timedelta(seconds=30)),
            (simulator, 2, "simulator.health", now-timedelta(seconds=30)),
            (live, 3, "ops.resources", now),
        ):
            session.add(ProbeCall(id=call_id, incident_id=incident_id, step_no=step,
                                  catalog_id=catalog, outcome="RESERVED", created_at=stamp))
    recovered = await asyncio.wait_for(recover_abandoned_reservations(
        sessions_fixture, "lab", incident_id, now=now, wait=False,
    ), timeout=2)
    assert recovered == 1
    assert await asyncio.wait_for(recover_abandoned_reservations(
        sessions_fixture, "lab", incident_id, now=now, wait=False,
    ), timeout=2) == 0
    async with sessions_fixture() as session:
        op = await session.get(ProbeCall, operational)
        sim = await session.get(ProbeCall, simulator)
        pending = await session.get(ProbeCall, live)
        ev = await session.get(Evidence, op.evidence_id)
        assert op.outcome == "UNAVAILABLE" and ev.validity == "INVALID" and '"ABANDONED"' in ev.redacted_excerpt
        assert sim.outcome == pending.outcome == "RESERVED" and sim.evidence_id is None and pending.evidence_id is None
        assert (await session.get(Incident, incident_id)).probe_used == 3


async def test_corrupt_reserved_with_evidence_fails_closed_without_replacing_record(sessions_fixture):
    incident_id = await _incident(sessions_fixture)
    now = datetime.now(UTC)
    call_id, evidence_id = uuid4(), uuid4()
    body = '{"kind":"service_dependencies","status":"OBSERVED"}'
    async with sessions_fixture() as session, session.begin():
        session.add(Evidence(id=evidence_id, tenant_id="lab", incident_id=incident_id,
                             target_id="checkout", source="ops.dependencies",
                             source_version=OPS_SOURCE_VERSION, target_version=None,
                             observed_at=now, expires_at=now+timedelta(days=1),
                             sha256=hashlib.sha256(body.encode()).hexdigest(),
                             redacted_excerpt=body, classification="INTERNAL", validity="VALID"))
        await session.flush()
        session.add(ProbeCall(id=call_id, incident_id=incident_id, step_no=1,
                              catalog_id="ops.dependencies", outcome="RESERVED",
                              evidence_id=evidence_id, created_at=now-timedelta(seconds=30)))
    with pytest.raises(ProbeDenied, match="already has evidence"):
        await asyncio.wait_for(recover_abandoned_reservations(
            sessions_fixture, "lab", incident_id, now=now, wait=False,
        ), timeout=2)
    async with sessions_fixture() as session:
        call = await session.get(ProbeCall, call_id)
        ev = await session.get(Evidence, evidence_id)
        assert call.outcome == "RESERVED" and call.evidence_id == evidence_id
        assert ev.redacted_excerpt == body and ev.validity == "VALID"
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 1


async def test_future_persisted_reservation_does_not_extend_bounded_recovery_forever(sessions_fixture):
    incident_id = await _incident(sessions_fixture)
    call_id = uuid4()
    async with sessions_fixture() as session, session.begin():
        session.add(ProbeCall(id=call_id, incident_id=incident_id, step_no=1,
                              catalog_id="ops.health", outcome="RESERVED",
                              created_at=datetime.now(UTC)+timedelta(minutes=10)))
    # Documented maximum catalog lease is 2s + 5s grace + 0.5s, not the
    # anomalous stored future timestamp. Outer diagnostic deadline only.
    assert await asyncio.wait_for(recover_abandoned_reservations(
        sessions_fixture, "lab", incident_id, wait=True,
    ), timeout=12) == 0
    async with sessions_fixture() as session:
        row = await session.get(ProbeCall, call_id)
        assert row.outcome == "RESERVED" and row.evidence_id is None
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 0


async def test_only_expired_mixed_catalog_rows_terminate_without_replaying_other_scope(sessions_fixture):
    incident_id = await _incident(sessions_fixture)
    now = datetime.now(UTC)
    owned, other = uuid4(), uuid4()
    async with sessions_fixture() as session, session.begin():
        for call_id, step, catalog in ((owned, 1, "ops.dependencies"), (other, 2, "simulator.health")):
            session.add(ProbeCall(id=call_id, incident_id=incident_id, step_no=step,
                                  catalog_id=catalog, outcome="RESERVED", created_at=now-timedelta(seconds=30)))
    assert await asyncio.wait_for(recover_abandoned_reservations(
        sessions_fixture, "lab", incident_id, now=now, wait=False,
    ), timeout=2) == 1
    async with sessions_fixture() as session:
        op = await session.get(ProbeCall, owned)
        sim = await session.get(ProbeCall, other)
        assert op.outcome == "UNAVAILABLE" and sim.outcome == "RESERVED"
        assert sim.evidence_id is None
