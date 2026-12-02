from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from backend.incident_command import incident_register
from backend.models import Incident


async def exercise_register(sessions, tenant):
    cutoff = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def row(number, created, scope):
        return Incident(id=UUID(int=seed + number), tenant_id=scope, client_key=str(number),
                        target_id="fixture", request_sha256="a" * 64, created_at=created,
                        phase_entered_at=created, status_projection="DISPATCH_PENDING")

    seed = uuid4().int >> 8 << 8
    async with sessions.begin() as session:
        session.add_all(row(number, cutoff, tenant) for number in range(1, 56))
        session.add(row(99, cutoff, tenant + "-other"))

    async with sessions() as session:
        first = await incident_register(session, tenant, window="all", limit=12, now=cutoff)
    assert first["counts"]["total"] == 55
    assert first["next_cursor"] and first["page_cursor"] and len(first["rows"]) == 12

    later = cutoff + timedelta(seconds=1)
    async with sessions.begin() as session:
        session.add(row(98, later, tenant))
    seen = [item["id"] for item in first["rows"]]
    cursor = first["next_cursor"]
    while cursor:
        async with sessions() as session:
            result = await incident_register(session, tenant, window="all", limit=12, cursor=cursor, now=later)
        assert result["counts"]["total"] == 55
        seen.extend(item["id"] for item in result["rows"])
        cursor = result["next_cursor"]
    assert seen == [str(UUID(int=seed + number)) for number in range(55, 0, -1)]

    async with sessions() as session:
        previous = await incident_register(session, tenant, window="all", limit=12, cursor=first["page_cursor"], now=later)
    assert previous["rows"] == first["rows"]
    for scope, window, cursor in ((tenant + "-other", "all", first["next_cursor"]),
                                  (tenant, "1h", first["next_cursor"]), (tenant, "all", "invalid")):
        async with sessions() as session:
            with pytest.raises(ValueError):
                await incident_register(session, scope, window=window, limit=12, cursor=cursor, now=later)


@pytest.mark.asyncio
async def test_incident_register_pages_past_fifty_and_holds_admission_boundary(sessions_fixture):
    await exercise_register(sessions_fixture, "paging-sqlite")


@pytest.mark.asyncio
async def test_server_generated_timestamps_do_not_repeat_boundary_record(sessions_fixture):
    tenant = "default-created-at"
    async with sessions_fixture.begin() as session:
        session.add_all(Incident(tenant_id=tenant, client_key=str(number), target_id="fixture",
                                 request_sha256="a" * 64) for number in range(16))
    async with sessions_fixture() as session:
        first = await incident_register(session, tenant, limit=12)
    async with sessions_fixture() as session:
        second = await incident_register(session, tenant, limit=12, cursor=first["next_cursor"])
    assert len(second["rows"]) == 4 and second["next_cursor"] is None
    assert len({row["id"] for row in first["rows"] + second["rows"]}) == 16


@pytest.mark.integration
@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_native_incident_register_pages_past_fifty_and_holds_admission_boundary(native_sessions_fixture):
    tenant = "paging-" + uuid4().hex[:16]
    try:
        await exercise_register(native_sessions_fixture, tenant)
    finally:
        # The native suite shares a database and admission capacity across tenants.
        async with native_sessions_fixture.begin() as session:
            await session.execute(delete(Incident).where(Incident.tenant_id.in_((tenant, tenant + "-other"))))
