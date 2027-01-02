"""A terminal transition committed after selection must win over a stale lease reader."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models import Base, Incident, OutboxEntry
from backend.workers.outbox import claim_intent_batch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transition", ["delivered_at", "dead_lettered_at", "available_at"]
)
async def test_interleaved_terminal_or_delayed_row_is_not_claimed(tmp_path, transition):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mixed.sqlite'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    selected = asyncio.Event()
    transitioned = asyncio.Event()

    class ParkedSession(AsyncSession):
        async def execute(self, stmt, *args, **kwargs):
            result = await super().execute(stmt, *args, **kwargs)
            if stmt.is_select:
                selected.set()
                await asyncio.wait_for(transitioned.wait(), 10)
            return result

    parked = async_sessionmaker(engine, class_=ParkedSession, expire_on_commit=False)
    try:
        async with engine.begin() as cx:
            await cx.run_sync(Base.metadata.create_all)
        keys = []
        async with sessions.begin() as sx:
            for index in range(2):
                inc = Incident(
                    tenant_id="demo",
                    client_key=str(index),
                    request_sha256="1" * 64,
                    target_id="sim",
                )
                sx.add(inc)
                await sx.flush()
                entry = OutboxEntry(incident_id=inc.id, kind="START_WORKFLOW")
                sx.add(entry)
                await sx.flush()
                keys.append(entry.id)
        async with asyncio.TaskGroup() as group:
            lookup = group.create_task(
                claim_intent_batch(
                    parked, tenant_filter="demo", domain="temporal", limit=3
                )
            )
            await asyncio.wait_for(selected.wait(), 10)
            async with sessions.begin() as sx:
                stamp = datetime.now(UTC) + timedelta(minutes=3)
                await sx.execute(
                    update(OutboxEntry)
                    .where(OutboxEntry.id == keys[0])
                    .values({transition: stamp})
                )
            transitioned.set()
        assert [claim[0] for claim in lookup.result()] == keys[1:]
        async with sessions() as sx:
            assert (await sx.get(OutboxEntry, keys[0])).attempt == 0
    finally:
        await engine.dispose()
