from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from backend.models import Incident, IncidentCoordination, UIEvent
from backend.operational_governance import audit_page


@pytest.mark.integration
@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_native_audit_pages_keep_scope_and_exact_tie_order(native_sessions_fixture):
    tenant = "audit-paging-" + uuid4().hex[:12]
    now = datetime.now(timezone.utc)
    incident_id = uuid4()
    actor = "oidc:" + "1" * 32
    async with native_sessions_fixture.begin() as session:
        session.add(Incident(id=incident_id, tenant_id=tenant, client_key="audit-paging", target_id="fixture",
                             request_sha256="a" * 64, status_projection="VERIFIED"))
        await session.flush()
        session.add_all(UIEvent(tenant_id=tenant, incident_id=incident_id, created_at=now,
                                kind="ADMITTED", projection_version=number) for number in range(1, 56))
        session.add_all(IncidentCoordination(tenant_id=tenant, incident_id=incident_id, revision=revision,
                                            changed_at=now, changed_by=identity)
                        for revision, identity in [(1, "fixture@example.invalid"), (2, actor)])

    async def read(category="events", *, cursor=None, scope=tenant, query="", end=now):
        async with native_sessions_fixture() as session:
            return await audit_page(session, scope, category, "1h", 12, now=end, cursor=cursor, query=query)

    first = await read()
    cursor = first["next_cursor"]
    records = first["records"][:]
    later = now + timedelta(seconds=1)
    async with native_sessions_fixture.begin() as session:
        session.add(UIEvent(tenant_id=tenant, incident_id=incident_id, created_at=later,
                            kind="ADMITTED", projection_version=56))
    while cursor:
        page = await read(cursor=cursor, end=later)
        assert page["end_at"] == first["end_at"]
        records.extend(page["records"])
        cursor = page["next_cursor"]
    ids = [int(row["record_id"]) for row in records]
    assert len(ids) == 55 and ids == sorted(set(ids), reverse=True)
    assert all(row["actor"] is None for row in records)
    with pytest.raises(ValueError):
        await read(cursor=first["next_cursor"], scope=tenant + "-other")
    with pytest.raises(ValueError):
        await read(cursor=first["next_cursor"], query="ADMITTED")
    coordination = (await read("coordination"))["records"]
    assert [row["actor"] for row in coordination] == [actor, None]
    assert (await read("coordination", query=actor))["records"] == coordination[:1]
    assert (await read("coordination", query="fixture@example.invalid"))["records"] == []
