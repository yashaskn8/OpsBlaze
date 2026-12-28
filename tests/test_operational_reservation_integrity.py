"""Fault-injection controls for the real local operational gateway and durable scope."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_defensive_runtime_hardening import _write_reg

from backend.models import Evidence, Incident, ProbeCall
from backend.probes import operational_gateway as gateway
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_targets import (
    clear_operational_target_cache,
    get_operational_target,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident


def _register(tmp_path, monkeypatch, *tenants):
    # Dependencies are registry observations, so these tests never connect to the health URL.
    registry = _write_reg(tmp_path, [{"tenant_id": t, "target_id": "target",
        "health_endpoints": {"svc": "http://127.0.0.1:1/not-invoked"}} for t in tenants])
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(registry))
    clear_operational_target_cache()


async def _admit(sessions, tenant):
    async with sessions() as session:
        return await admit_incident(session, tenant, uuid4().hex, IncidentCreate(target_id="target"))


@pytest.mark.asyncio
async def test_late_terminal_result_is_subject_to_the_same_tenant_evidence_checks(
    sessions_fixture, tmp_path, monkeypatch,
):
    await _late_terminal_contract(sessions_fixture, tmp_path, monkeypatch)


@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_native_late_terminal_result_has_the_same_tenant_integrity_checks(
    native_sessions_fixture, tmp_path, monkeypatch,
):
    await _late_terminal_contract(native_sessions_fixture, tmp_path, monkeypatch)


async def _late_terminal_contract(sessions, tmp_path, monkeypatch):
    suffix = uuid4().hex[:12]
    a, b = "late-a-"+suffix, "late-b-"+suffix
    _register(tmp_path, monkeypatch, a, b)
    try:
        inc_a, inc_b = await _admit(sessions, a), await _admit(sessions, b)
        cfg_a, cfg_b = get_operational_target(a, "target"), get_operational_target(b, "target")
        done_a = await gateway.invoke_operational_probe(sessions, a, inc_a.id, 1, "ops.dependencies", cfg_a)
        done_b = await gateway.invoke_operational_probe(sessions, b, inc_b.id, 1, "ops.dependencies", cfg_b)
        assert done_a.outcome == done_b.outcome == "OK"
        async with sessions() as session:
            call_a = await session.scalar(select(ProbeCall).where(ProbeCall.incident_id == inc_a.id))
            received = gateway._Reservation(call_a.id, 512, 2000, 1)
        now = datetime.now(UTC)
        async def late_result():
            return await gateway._publish(sessions, a, inc_a.id, received, "ops.dependencies",
                cfg_a, {"kind":"unused"}, "VALID", now, now)
        # Existing correct terminal receipt remains reusable, no duplicate.
        assert (await late_result()).evidence_id == done_a.evidence_id
        async with sessions.begin() as session:
            row = await session.get(ProbeCall, received.call_id)
            row.evidence_id = done_b.evidence_id  # corrupt owned test linkage
        with pytest.raises(ProbeDenied, match="integrity"):
            await late_result()
        async with sessions() as session:
            assert await session.scalar(select(func.count()).select_from(Evidence).where(
                Evidence.incident_id.in_([inc_a.id, inc_b.id]))) == 2
    finally:
        clear_operational_target_cache()


@pytest.mark.asyncio
async def test_abandoned_call_recovery_cannot_rebind_another_incident(sessions_fixture, tmp_path, monkeypatch):
    await _abandoned_contract(sessions_fixture, tmp_path, monkeypatch)


@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_native_abandoned_recovery_cannot_rebind_another_incident(
    native_sessions_fixture, tmp_path, monkeypatch,
):
    await _abandoned_contract(native_sessions_fixture, tmp_path, monkeypatch)


async def _abandoned_contract(sessions, tmp_path, monkeypatch):
    suffix = uuid4().hex[:12]
    a, b = "abandoned-a-"+suffix, "abandoned-b-"+suffix
    _register(tmp_path, monkeypatch, a, b)
    try:
        inc_a, inc_b = await _admit(sessions, a), await _admit(sessions, b)
        stale = uuid4()
        async with sessions.begin() as session:
            incident = await session.get(Incident, inc_b.id)
            incident.probe_used = 1
            session.add(ProbeCall(id=stale, incident_id=inc_b.id, step_no=1,
                catalog_id="ops.dependencies", outcome="RESERVED",
                created_at=datetime.now(UTC)-timedelta(seconds=30)))
        assert not await gateway._terminalize_abandoned(sessions, a, inc_a.id, stale)
        async with sessions() as session:
            original = await session.get(ProbeCall, stale)
            assert original.outcome == "RESERVED" and original.evidence_id is None
        assert await gateway._terminalize_abandoned(sessions, b, inc_b.id, stale)
        assert not await gateway._terminalize_abandoned(sessions, b, inc_b.id, stale)
        async with sessions() as session:
            row = await session.get(ProbeCall, stale)
            evidence = await session.get(Evidence, row.evidence_id)
            assert evidence.tenant_id == b and evidence.incident_id == inc_b.id
            assert row.outcome == "UNAVAILABLE" and evidence.validity == "INVALID"
    finally:
        clear_operational_target_cache()
