"""Native PostgreSQL lease regression; uses only disposable simulator incidents."""

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from backend.models import OutboxEntry
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.workers.outbox import acknowledge_claim, claim_intent_batch
from backend.workers.outbox_timing import temporal_claim_delay


@pytest.mark.integration
@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_postgres_concurrent_claim_lease_and_stale_ack(native_sessions_fixture):
    sessions = native_sessions_fixture
    tenant = f"lease-{uuid4().hex[:16]}"
    async with sessions() as session:
        incident = await admit_incident(
            session, tenant, "lease-regression", IncidentCreate(target_id="checkout"),
        )
    before = datetime.now(timezone.utc)
    batches = await asyncio.gather(
        claim_intent_batch(sessions, tenant_filter=tenant, limit=10),
        claim_intent_batch(sessions, tenant_filter=tenant, limit=10),
    )
    claims = [claim for batch in batches for claim in batch]
    assert len(claims) == 1
    original = claims[0]
    assert original[2] == str(incident.id) and original[5] == 1
    async with sessions() as session:
        row = await session.get(OutboxEntry, original[0])
        assert row.available_at >= before + timedelta(seconds=temporal_claim_delay(1, 10))
        assert row.delivered_at is None

    assert await claim_intent_batch(sessions, tenant_filter=tenant, limit=10) == []

    # Simulate lease expiry in the disposable test store, without real delays.
    async with sessions.begin() as session:
        row = await session.get(OutboxEntry, original[0])
        row.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    retried = await claim_intent_batch(sessions, tenant_filter=tenant, limit=10)
    assert len(retried) == 1 and retried[0][0] == original[0]
    assert retried[0][5] == 2
    assert not await acknowledge_claim(sessions, original)
    assert await acknowledge_claim(sessions, retried[0])
    assert await claim_intent_batch(sessions, tenant_filter=tenant, limit=10) == []
