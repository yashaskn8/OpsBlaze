"""Actual local outbox transactions, no Temporal service or real effects."""

import asyncio

import pytest
from sqlalchemy import select

from backend.models import OutboxEntry
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.workers import dispatcher


async def _two(sessions):
    incidents = []
    for key in ("first", "second"):
        async with sessions() as session:
            incidents.append(await admit_incident(
                session, "local-tenant", key, IncidentCreate(target_id="local-fixture"),
            ))
    return incidents


@pytest.mark.asyncio
@pytest.mark.parametrize("batch_ack", [True, False])
async def test_child_cancel_keeps_lease_and_waits_for_healthy_sibling(
    sessions_fixture, monkeypatch, batch_ack,
):
    sessions = sessions_fixture
    first, second = await _two(sessions)
    started = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()
    ended = asyncio.Event()

    async def deliver(_client, intent):
        if intent[2] == str(first.id):
            await started.wait()
            cancelled.set()
            raise asyncio.CancelledError
        assert intent[2] == str(second.id)
        started.set()
        try:
            await release.wait()
        finally:
            ended.set()

    monkeypatch.setattr(dispatcher, "deliver_intent", deliver)
    if not batch_ack:
        real = dispatcher.acknowledge_claim

        async def ack(sessions, intent):
            return await real(sessions, intent)

        monkeypatch.setattr(dispatcher, "acknowledge_claim", ack)
    batch = asyncio.create_task(dispatcher.dispatch_batch(None, sessions, concurrency=2))
    try:
        await asyncio.wait_for(cancelled.wait(), 3)
        for _ in range(5):
            await asyncio.sleep(0)
        assert not batch.done()
        assert not ended.is_set()
        release.set()
        assert await asyncio.wait_for(batch, 3) == 2
        assert ended.is_set()
    finally:
        release.set()
        if not batch.done():
            batch.cancel()
        await asyncio.gather(batch, return_exceptions=True)
    async with sessions() as session:
        rows = {row.incident_id: row for row in await session.scalars(select(OutboxEntry))}
        assert rows[first.id].delivered_at is None
        assert rows[first.id].attempt == 1
        assert rows[second.id].attempt == 1
        assert rows[second.id].delivered_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("batch_ack", [True, False])
async def test_parent_cancellation_drains_all_children_without_ack(
    sessions_fixture, monkeypatch, batch_ack,
):
    sessions = sessions_fixture
    await _two(sessions)
    started, stopped = set(), set()
    both = asyncio.Event()

    async def deliver(_client, intent):
        started.add(intent[0])
        if len(started) == 2:
            both.set()
        try:
            await asyncio.Future()
        finally:
            stopped.add(intent[0])

    monkeypatch.setattr(dispatcher, "deliver_intent", deliver)
    if not batch_ack:
        real = dispatcher.acknowledge_claim

        async def ack(sessions, intent):
            return await real(sessions, intent)

        monkeypatch.setattr(dispatcher, "acknowledge_claim", ack)
    batch = asyncio.create_task(dispatcher.dispatch_batch(None, sessions, concurrency=2))
    await asyncio.wait_for(both.wait(), 3)
    batch.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(batch, 3)
    assert stopped == started
    async with sessions() as session:
        rows = (await session.scalars(select(OutboxEntry))).all()
        assert len(rows) == 2
        assert all(row.attempt == 1 and row.delivered_at is None for row in rows)


@pytest.mark.asyncio
async def test_batch_retains_causal_claim_order_and_concurrency_limit(
    sessions_fixture, monkeypatch,
):
    sessions = sessions_fixture
    await _two(sessions)
    active = 0
    high = 0

    async def deliver(_client, _intent):
        nonlocal active, high
        active += 1
        high = max(high, active)
        await asyncio.sleep(0)
        active -= 1

    monkeypatch.setattr(dispatcher, "deliver_intent", deliver)
    assert await dispatcher.dispatch_batch(None, sessions, concurrency=1) == 2
    assert high == 1 and active == 0
    async with sessions() as session:
        rows = (await session.scalars(select(OutboxEntry))).all()
        assert all(row.attempt == 1 and row.delivered_at is not None for row in rows)
