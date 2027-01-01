"""Native, disposable lab for transaction loss and sustained admission under skew."""

from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.schemas import IncidentCreate
from backend.services import RateLimited, admit_incident
from backend.settings import Settings
from tests.native_cluster import isolated_database, migrated_cluster


def _settings(url):
    return Settings(
        database_url=url,
        max_active_incidents_global=300,
        max_active_incidents_per_tenant=100,
        admission_limit_per_minute=500,
    )


def _hold_before_commit(url, ready):
    def staged(_incident):
        ready.set()
        time.sleep(60)
        raise TimeoutError("parent did not terminate the test process")

    async def writer():
        engine = create_async_engine(url)
        async with async_sessionmaker(engine)() as s:
            await admit_incident(
                s,
                "hot",
                "interrupted",
                IncidentCreate(target_id="svc"),
                stage_admission=staged,
                settings=_settings(url),
            )

    asyncio.run(writer())


async def _run(url):
    engine = create_async_engine(url, pool_size=16, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = _settings(url)

    async def counts():
        async with sessions() as s:
            return list(
                (
                    await s.execute(
                        text("""
                SELECT (SELECT count(*) FROM incident), (SELECT count(*) FROM outbox),
                       (SELECT count(*) FROM policy_assignment), (SELECT count(*) FROM ui_event),
                       (SELECT sum(active_count) FROM admission_capacity_shard),
                       (SELECT coalesce(sum(active_count), 0) FROM admission_tenant_active),
                       (SELECT coalesce(sum(accepted), 0) FROM admission_usage)
            """)
                    )
                ).one()
            )

    async def submit(tenant, key):
        async with sessions() as s:
            try:
                return (
                    await admit_incident(s, tenant, key, IncidentCreate(target_id="svc"), settings=settings)
                ).id
            except RateLimited:
                return None

    async def burst(pairs):
        start = time.perf_counter()
        ids = []
        for i in range(0, len(pairs), 16):
            ids.extend(await asyncio.gather(*(submit(*p) for p in pairs[i : i + 16])))
        wall = time.perf_counter() - start
        accepted = [i for i in ids if i is not None]
        return {
            "requests": len(ids),
            "successes": len(accepted),
            "distinct": len(set(accepted)),
            "wall_s": round(wall, 4),
            "successful_rps": round(len(accepted) / wall, 2),
        }

    try:
        before = await counts()
        assert before == [0] * 7
        hot = await burst([("hot", "interrupted")] + [("hot", str(i)) for i in range(127)])
        assert hot["successes"] == hot["distinct"] == 100
        mixed = await burst([(f"other-{i % 12}", str(i)) for i in range(256)])
        assert mixed["successes"] == mixed["distinct"] == 200
        saturated = await burst([("last", str(i)) for i in range(32)])
        assert saturated["successes"] == 0
        replay = await burst([("hot", "interrupted")] * 64)
        assert replay["successes"] == 64 and replay["distinct"] == 1
        final = await counts()
        assert final == [300] * 7
        return {
            "before_retry": before,
            "hot": hot,
            "mixed": mixed,
            "saturated": saturated,
            "replay": replay,
            "final": final,
        }
    finally:
        await engine.dispose()


if __name__ == "__main__":
    ctx = mp.get_context("spawn")
    with migrated_cluster() as cluster, isolated_database(cluster) as urls:
        db = urls["OPSBLAZE_DATABASE_URL"]
        event = ctx.Event()
        proc = ctx.Process(target=_hold_before_commit, args=(db, event))
        proc.start()
        try:
            assert event.wait(30), "never reached the pre-commit barrier"
        finally:
            proc.terminate()
            proc.join(10)
            assert proc.exitcode not in (0, None)
            proc.close()
        result = asyncio.run(_run(db))
        output = Path(".venv/o3/admission_crash.json")
        output.parent.mkdir(exist_ok=True, parents=True)
        output.write_text(json.dumps(result, indent=2))
        print(json.dumps(result))
