"""Interleave real file-backed transactions where SELECT FOR UPDATE is a no-op."""
import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models import Base, Incident, OutboxEntry
from backend.workers.outbox import acknowledge_claim, claim_intent_batch


@pytest.mark.parametrize("domain", ["temporal", "experience"])
@pytest.mark.asyncio
async def test_only_committed_lease_owners_get_claims(tmp_path, domain):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'outbox.sqlite'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    readers = asyncio.Barrier(4)

    class ConcurrentReader(AsyncSession):
        async def execute(self, stmt, *args, **kwargs):
            result = await super().execute(stmt, *args, **kwargs)
            if stmt.is_select:
                # All four consumers now have the same real candidate rows.
                # Do not mock a database write, lock or transaction outcome.
                await asyncio.wait_for(readers.wait(), timeout=5)
            return result

    concurrent = async_sessionmaker(engine, class_=ConcurrentReader, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as session:
            for n in range(3):
                inc = Incident(tenant_id="race", client_key=str(n), request_sha256="0" * 64, target_id="sim")
                session.add(inc)
                await session.flush()
                start = OutboxEntry(incident_id=inc.id, kind="START_WORKFLOW", attempt=n)
                session.add(start)
                if domain == "experience":
                    start.delivered_at = datetime.now(UTC)
                    await session.flush()
                    session.add(OutboxEntry(incident_id=inc.id, kind="PROJECT_EXPERIENCE", attempt=n))
        async def claim(maker):
            return await claim_intent_batch(maker, tenant_filter="race", domain=domain, limit=5)
        batches = await asyncio.gather(*(claim(concurrent) for _ in range(4)))
        issued = [item for batch in batches for item in batch]
        counts = Counter(item[0] for item in issued)
        assert len(issued) == len(counts) == 3, counts
        assert sorted(c[5] for c in issued) == [1, 2, 3]
        assert await claim(sessions) == []
        # A disappeared worker's lease must expire before another can reclaim.
        async with sessions.begin() as session:
            rows = await session.scalars(select(OutboxEntry).where(OutboxEntry.delivered_at.is_(None)))
            for row in rows:
                row.available_at = datetime.now(UTC) - timedelta(seconds=1)
        retried = await claim(sessions)
        assert len(retried) == 3
        for old in issued:
            assert not await acknowledge_claim(sessions, old)
        for new in retried:
            assert await acknowledge_claim(sessions, new)
        assert await claim(sessions) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_projection_claim_survives_worker_process_death(tmp_path, monkeypatch):
    """Kill a real consumer after lease commit, before ACK; use a logical clock for expiry."""
    import json
    import sys
    from pathlib import Path

    from backend.workers import outbox

    url = f"sqlite+aiosqlite:///{tmp_path / 'restart.sqlite'}"
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    child = None
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as session:
            inc = Incident(tenant_id="restart", client_key="one", request_sha256="0" * 64, target_id="sim")
            session.add(inc)
            await session.flush()
            session.add(OutboxEntry(incident_id=inc.id, kind="START_WORKFLOW", delivered_at=datetime.now(UTC)))
            await session.flush()
            projection = OutboxEntry(incident_id=inc.id, kind="PROJECT_EXPERIENCE")
            session.add(projection)
            await session.flush()
            entry_id = projection.id
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", """
import asyncio, json, sys
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from backend.workers.outbox import claim_intent
async def main():
    engine = create_async_engine(sys.argv[1])
    claim = await claim_intent(async_sessionmaker(engine), "restart", domain="experience")
    print(json.dumps(claim), flush=True)
    await asyncio.Event().wait()
asyncio.run(main())
""", url, cwd=Path(__file__).resolve().parents[1],
            stdout=asyncio.subprocess.PIPE,
        )
        old = tuple(json.loads(await asyncio.wait_for(child.stdout.readline(), timeout=30)))
        assert old[0] == entry_id and old[5] == 1
        child.kill()
        await asyncio.wait_for(child.wait(), timeout=10)
        async with sessions() as session:
            row = await session.get(OutboxEntry, entry_id)
            assert row.delivered_at is None and row.attempt == 1
            expiry = row.available_at.replace(tzinfo=UTC)

        class Clock(datetime):
            instant = expiry - timedelta(microseconds=1)

            @classmethod
            def now(cls, tz=None):
                return cls.instant.astimezone(tz)

        monkeypatch.setattr(outbox, "datetime", Clock)
        assert await outbox.claim_intent(sessions, "restart", domain="experience") is None
        Clock.instant = expiry + timedelta(microseconds=1)
        new = await outbox.claim_intent(sessions, "restart", domain="experience")
        assert new[0] == entry_id and new[5] == 2
        assert not await acknowledge_claim(sessions, old)
        assert await acknowledge_claim(sessions, new)
        assert await outbox.claim_intent(sessions, "restart", domain="experience") is None
    finally:
        if child is not None and child.returncode is None:
            child.kill()
            await child.wait()
        await engine.dispose()
