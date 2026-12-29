import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.models import OutboxEntry
from backend.workers.dispatcher import (
    claim_intent,
    dispatch_batch,
    dispatch_once,
    workflow_id,
)


def test_workflow_identity_is_stable() -> None:
    incident_id = uuid4()
    assert workflow_id("tenant-1", incident_id) == f"opsblaze/tenant-1/{incident_id}"


@pytest.mark.asyncio
async def test_dispatch_failure_retains_outbox(sessions_fixture) -> None:
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    sessions = sessions_fixture
    async with sessions() as session:
        await admit_incident(session, "a", "key", IncidentCreate(target_id="test"))

    with patch(
        "backend.workers.dispatcher.deliver_intent",
        new_callable=AsyncMock,
        side_effect=ConnectionError("Temporal unavailable"),
    ):
        assert await dispatch_once(AsyncMock(), sessions)
    async with sessions() as session:
        row = await session.scalar(select(OutboxEntry))
        assert row.delivered_at is None
        assert row.attempt == 1


@pytest.mark.asyncio
async def test_stalled_temporal_delivery_leaves_retry_pending_and_batch_continues(
    sessions_fixture, monkeypatch,
):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    async with sessions_fixture() as session:
        stalled = await admit_incident(session, "a", "stalled", IncidentCreate(target_id="test-a"))
    async with sessions_fixture() as session:
        healthy = await admit_incident(session, "a", "healthy", IncidentCreate(target_id="test-b"))

    class Client:
        async def start_workflow(self, _workflow, *, id, **_options):
            if id == workflow_id("a", stalled.id):
                await asyncio.Event().wait()

    monkeypatch.setattr("backend.workers.dispatcher.DELIVERY_TIMEOUT_SECONDS", 0.05, raising=False)
    count = await asyncio.wait_for(dispatch_batch(Client(), sessions_fixture), timeout=1)
    assert count == 2
    async with sessions_fixture() as session:
        entries = {row.incident_id: row for row in await session.scalars(select(OutboxEntry))}
        assert entries[stalled.id].delivered_at is None
        assert entries[stalled.id].attempt == 1
        assert entries[healthy.id].delivered_at is not None


@pytest.mark.asyncio
async def test_cancel_signal_cannot_overtake_unacknowledged_start(sessions_fixture):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident, request_cancellation

    async with sessions_fixture() as session:
        incident = await admit_incident(
            session, "t", "race", IncidentCreate(target_id="checkout")
        )
    async with sessions_fixture() as session:
        await request_cancellation(session, "t", incident.id, 1)
    async with sessions_fixture() as session, session.begin():
        start = await session.scalar(
            select(OutboxEntry).where(OutboxEntry.kind == "START_WORKFLOW")
        )
        start.available_at = datetime.now(UTC) + timedelta(minutes=5)
        start_id = start.id

    assert await claim_intent(sessions_fixture) is None

    async with sessions_fixture() as session, session.begin():
        start = await session.get(OutboxEntry, start_id)
        start.delivered_at = datetime.now(UTC)

    claimed = await claim_intent(sessions_fixture)
    assert claimed is not None and claimed[3] == "CANCEL_WORKFLOW"


@pytest.mark.asyncio
async def test_later_signals_wait_for_oldest_unacknowledged_intent(sessions_fixture):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    async with sessions_fixture() as session:
        first = await admit_incident(
            session, "tenant-a", "a", IncidentCreate(target_id="checkout"),
        )
    async with sessions_fixture() as session:
        second = await admit_incident(
            session, "tenant-b", "b", IncidentCreate(target_id="checkout"),
        )
    async with sessions_fixture() as session, session.begin():
        starts = (await session.scalars(
            select(OutboxEntry).where(OutboxEntry.kind == "START_WORKFLOW")
        )).all()
        for row in starts:
            row.delivered_at = datetime.now(UTC)
        oldest = OutboxEntry(
            incident_id=first.id, kind="ACKNOWLEDGE_REVIEW",
            available_at=datetime.now(UTC) + timedelta(minutes=10),
        )
        session.add(oldest)
        await session.flush()
        later = OutboxEntry(
            incident_id=first.id, kind="CANCEL_WORKFLOW",
        )
        other = OutboxEntry(
            incident_id=second.id, kind="CANCEL_WORKFLOW",
        )
        session.add_all([later, other])
        await session.flush()
        oldest_id, later_id, other_id = oldest.id, later.id, other.id

    claimed = await claim_intent(sessions_fixture)
    assert claimed is not None and claimed[0] == other_id
    # The earlier signal is backed off; the later one must not leapfrog it.
    assert await claim_intent(sessions_fixture) is None

    async with sessions_fixture() as session, session.begin():
        (await session.get(OutboxEntry, oldest_id)).available_at = (
            datetime.now(UTC) - timedelta(seconds=1)
        )
        (await session.get(OutboxEntry, other_id)).delivered_at = (
            datetime.now(UTC)
        )

    assert (await claim_intent(sessions_fixture))[0] == oldest_id
    assert await claim_intent(sessions_fixture) is None

    async with sessions_fixture() as session, session.begin():
        (await session.get(OutboxEntry, oldest_id)).delivered_at = (
            datetime.now(UTC)
        )
    assert (await claim_intent(sessions_fixture))[0] == later_id


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"plan_id": str(uuid4()), "approved": "false"},
    {"plan_id": str(uuid4()), "approved": 1},
    {"plan_id": "not-a-uuid", "approved": True},
    {"plan_id": str(uuid4()), "approved": True, "override": "yes"},
    {"approved": True},
    None,
])
async def test_redteam_poisoned_approval_outbox_cannot_signal_temporal(payload):
    from backend.workers.dispatcher import deliver_intent

    client = AsyncMock()
    intent = (1, "tenant", str(uuid4()), "PLAN_DECIDED", payload)
    with pytest.raises(ValueError):
        await deliver_intent(client, intent)
    client.get_workflow_handle.assert_not_called()


@pytest.mark.asyncio
async def test_redteam_older_dispatcher_cannot_ack_a_newer_delivery_claim(
    sessions_fixture,
):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    sessions = sessions_fixture
    async with sessions() as session:
        incident = await admit_incident(
            session, "tenant", "stale-ack", IncidentCreate(target_id="synthetic"),
        )
    async with sessions() as session, session.begin():
        start = await session.scalar(select(OutboxEntry).where(
            OutboxEntry.incident_id == incident.id,
            OutboxEntry.kind == "START_WORKFLOW",
        ))
        start.delivered_at = datetime.now(UTC)
        followup = OutboxEntry(
            incident_id=incident.id, kind="ACKNOWLEDGE_REVIEW",
        )
        session.add(followup)
        await session.flush()
        followup_id = followup.id

    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_delivery(*args, **kwargs):
        started.set()
        await release.wait()

    with patch(
        "backend.workers.dispatcher.deliver_intent",
        side_effect=delayed_delivery,
    ):
        older_task = asyncio.create_task(dispatch_once(AsyncMock(), sessions))
        await asyncio.wait_for(started.wait(), timeout=5)
        async with sessions() as session, session.begin():
            row = await session.get(OutboxEntry, followup_id)
            assert row.attempt == 1
            row.available_at = datetime.now(UTC) - timedelta(seconds=1)
        newer_claim = await claim_intent(sessions)
        assert newer_claim is not None
        assert newer_claim[0] == followup_id and newer_claim[5] == 2
        release.set()
        assert await asyncio.wait_for(older_task, timeout=5)

    async with sessions() as session:
        row = await session.get(OutboxEntry, followup_id)
        assert row.attempt == 2
        assert row.delivered_at is None


@pytest.mark.asyncio
async def test_delivery_errors_never_log_provider_or_payload_secrets(
    sessions_fixture, caplog,
):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    async with sessions_fixture() as session:
        await admit_incident(
            session, "tenant", "log-redaction",
            IncidentCreate(target_id="private-service"),
        )
    with patch(
        "backend.workers.dispatcher.deliver_intent",
        new_callable=AsyncMock,
        side_effect=ConnectionError("PRIVATE_PROVIDER_TOKEN=do-not-log"),
    ), caplog.at_level("WARNING", logger="backend.workers.dispatcher"):
        assert await dispatch_once(AsyncMock(), sessions_fixture)
    assert "do-not-log" not in caplog.text
    assert "PRIVATE_PROVIDER_TOKEN" not in caplog.text
    assert "ConnectionError" in caplog.text
    async with sessions_fixture() as session:
        row = await session.scalar(select(OutboxEntry))
        assert row.delivered_at is None and row.attempt == 1


@pytest.mark.asyncio
async def test_dispatch_claim_store_outage_is_retryable_and_redacted(
    sessions_fixture, caplog,
):
    with patch(
        "backend.workers.dispatcher.claim_intent",
        new_callable=AsyncMock,
        side_effect=ConnectionError("SECRET_DATABASE_URL=not-for-logs"),
    ), caplog.at_level("WARNING", logger="backend.workers.dispatcher"):
        assert not await dispatch_once(AsyncMock(), sessions_fixture)
    assert "SECRET_DATABASE_URL" not in caplog.text
    assert "not-for-logs" not in caplog.text
    assert "ConnectionError" in caplog.text


@pytest.mark.asyncio
async def test_dispatch_ack_outage_keeps_intent_for_stable_retry(
    sessions_fixture, caplog,
):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    async with sessions_fixture() as session:
        incident = await admit_incident(
            session, "tenant", "ack-outage",
            IncidentCreate(target_id="checkout"),
        )
    client = AsyncMock()
    with patch(
        "backend.workers.dispatcher.deliver_intent",
        new_callable=AsyncMock,
    ) as deliver, patch(
        "backend.workers.dispatcher.acknowledge_claim",
        new_callable=AsyncMock,
        side_effect=ConnectionError("SECRET_PROVIDER_RESPONSE=not-for-logs"),
    ), caplog.at_level("WARNING", logger="backend.workers.dispatcher"):
        assert await dispatch_once(client, sessions_fixture)
        deliver.assert_awaited_once()
    assert "SECRET_PROVIDER_RESPONSE" not in caplog.text
    assert "not-for-logs" not in caplog.text
    assert "ConnectionError" in caplog.text
    async with sessions_fixture() as session:
        pending = await session.scalar(select(OutboxEntry).where(
            OutboxEntry.incident_id == incident.id,
        ))
        assert pending.delivered_at is None and pending.attempt == 1


@pytest.mark.asyncio
async def test_batch_claim_persists_lease_covering_dispatch_budget(sessions_fixture):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.workers.outbox import claim_intent_batch
    from backend.workers.outbox_timing import temporal_claim_delay

    async with sessions_fixture() as session:
        await admit_incident(session, "tenant", "lease-budget", IncidentCreate(target_id="checkout"))
    before = datetime.now(UTC)
    claims = await claim_intent_batch(sessions_fixture, limit=10)
    assert len(claims) == 1 and claims[0][5] == 1
    async with sessions_fixture() as session:
        row = await session.get(OutboxEntry, claims[0][0])
        available = row.available_at
        if available.tzinfo is None:
            available = available.replace(tzinfo=UTC)
        assert available >= before + timedelta(seconds=temporal_claim_delay(1, 10))
    assert await claim_intent(sessions_fixture) is None


@pytest.fixture
async def persistent_dispatcher_sessions_fixture(tmp_path):
    # This single cancellation test checks durable outbox state after a
    # timed-out connection. An in-memory SQLite database is destroyed if
    # SQLAlchemy invalidates its only connection during cancellation.
    # Use disposable file-backed SQLite so reconnecting preserves the schema
    # and rows. All timeout values and delivery/ack assertions stay intact.
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from backend.models import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'dispatcher.sqlite'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stalled_ack_does_not_block_remaining_batch(persistent_dispatcher_sessions_fixture, monkeypatch):
    sessions_fixture = persistent_dispatcher_sessions_fixture
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.workers import dispatcher

    async with sessions_fixture() as session:
        first = await admit_incident(session, "tenant", "first-ack", IncidentCreate(target_id="first"))
    async with sessions_fixture() as session:
        second = await admit_incident(session, "tenant", "second-ack", IncidentCreate(target_id="second"))
    original_ack = dispatcher.acknowledge_claim

    async def stall_first(sessions, claim):
        if claim[2] == str(first.id):
            await asyncio.Event().wait()
        return await original_ack(sessions, claim)

    monkeypatch.setattr(dispatcher, "TEMPORAL_ITEM_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(dispatcher, "deliver_intent", AsyncMock())
    monkeypatch.setattr(dispatcher, "acknowledge_claim", stall_first)
    assert await asyncio.wait_for(dispatch_batch(AsyncMock(), sessions_fixture), timeout=2) == 2
    async with sessions_fixture() as session:
        entries = {row.incident_id: row for row in await session.scalars(select(OutboxEntry))}
        assert entries[first.id].delivered_at is None
        assert entries[second.id].delivered_at is not None


@pytest.mark.asyncio
async def test_batch_ack_outage_retains_intents_and_redacts_secrets(sessions_fixture, monkeypatch, caplog):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.workers import dispatcher

    async with sessions_fixture() as session:
        inc = await admit_incident(session, "tenant", "batch-ack-outage", IncidentCreate(target_id="checkout"))

    calls = 0

    class FailingAckSessions:
        def __call__(self):
            nonlocal calls
            calls += 1
            if calls == 1:
                return sessions_fixture()
            raise ConnectionError("SECRET_PG_PASS=do-not-leak")

    monkeypatch.setattr(dispatcher, "deliver_intent", AsyncMock())
    with caplog.at_level("WARNING", logger="backend.workers.dispatcher"):
        assert await dispatch_batch(AsyncMock(), FailingAckSessions(), limit=10) == 1
    assert calls >= 2
    assert "SECRET_PG_PASS" not in caplog.text
    assert "do-not-leak" not in caplog.text
    assert "Temporal outbox batch acknowledgment deferred" in caplog.text
    async with sessions_fixture() as session:
        row = await session.scalar(select(OutboxEntry).where(OutboxEntry.incident_id == inc.id))
        assert row.delivered_at is None and row.attempt == 1


@pytest.mark.asyncio
async def test_batch_timeout_records_deferred_telemetry(sessions_fixture, monkeypatch):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.workers import dispatcher

    async with sessions_fixture() as session:
        await admit_incident(session, "tenant", "batch-timeout-metric", IncidentCreate(target_id="checkout"))

    class HangingClient:
        async def start_workflow(self, *args, **kwargs):
            await asyncio.Event().wait()

    recorded = []
    monkeypatch.setattr(dispatcher, "DELIVERY_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(dispatcher, "record_outbox_delivered", lambda kind, status: recorded.append((kind, status)))
    assert await asyncio.wait_for(dispatch_batch(HangingClient(), sessions_fixture, limit=10), timeout=2) == 1
    assert recorded == [("START_WORKFLOW", "deferred")]


@pytest.mark.asyncio
async def test_acknowledge_claims_orders_by_id_and_ignores_stale_attempts(sessions_fixture):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.workers.outbox import acknowledge_claims, claim_intent_batch

    async with sessions_fixture() as session:
        await admit_incident(session, "tenant", "ack-order-1", IncidentCreate(target_id="svc-a"))
    async with sessions_fixture() as session:
        await admit_incident(session, "tenant", "ack-order-2", IncidentCreate(target_id="svc-b"))

    claims = await claim_intent_batch(sessions_fixture, limit=10)
    assert len(claims) == 2
    first_claim, second_claim = sorted(claims, key=lambda c: c[0])
    stale_first = (*first_claim[:5], 99)
    # Pass out-of-order with one stale attempt; only valid current attempt ACKs.
    assert await acknowledge_claims(sessions_fixture, [second_claim, stale_first]) == 1
    async with sessions_fixture() as session:
        r1 = await session.get(OutboxEntry, first_claim[0])
        r2 = await session.get(OutboxEntry, second_claim[0])
        assert r1.delivered_at is None
        assert r2.delivered_at is not None
