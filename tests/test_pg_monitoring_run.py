"""Native source-login isolation and competing monitoring commits."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.models import MonitoringObservation, MonitoringRun, MonitoringSource
from backend.monitoring_database import monitoring_engine, verify_ingest_role
from backend.monitoring_projection import snapshot_digest
from backend.monitoring_run_store import lookup_run, publish_run
from test_monitoring_projection import fixture

pytestmark = [pytest.mark.integration, pytest.mark.pg_e2e, pytest.mark.asyncio]


async def test_restricted_source_and_atomic_run(native_sessions_fixture):
    engine = monitoring_engine()
    role = engine.url.username
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tenant, source, other = ("monitor-" + uuid4().hex[:16] for _ in range(3))
    request = {"run_id": str(uuid4()), "tenant": tenant, "source": source, "config_sha256": "a" * 64}
    try:
        async with native_sessions_fixture.begin() as session:
            session.add_all([
                MonitoringSource(source_id=source, tenant_id=tenant, config_sha256="a" * 64,
                                 enabled=True, ingest_role=role),
                MonitoringSource(source_id=other, tenant_id=tenant, config_sha256="a" * 64, enabled=True),
            ])
        await verify_ingest_role(engine, request)
        with pytest.raises(ValueError):
            await verify_ingest_role(engine, {**request, "source": other})

        def evidence(stamp):
            observation, cycle = fixture()
            observation["observed_at"] = stamp
            observation["service_evidence"]["config_sha256"] = request["config_sha256"]
            cycle["source_id"] = source
            cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(observation)
            return observation, cycle

        async def commit(stamp):
            async with sessions() as session:
                return await publish_run(session, request, *evidence(stamp))

        first, second = await asyncio.gather(commit("2026-11-30T00:00:00Z"), commit("2026-11-30T00:00:01Z"))
        assert first == second
        async with sessions() as session:
            assert await lookup_run(session, request) == first
            assert len((await session.scalars(select(MonitoringObservation))).all()) == 1
            assert len((await session.scalars(select(MonitoringRun))).all()) == 1
            assert (await session.scalars(select(MonitoringSource.source_id))).all() == [source]

        for statement in ("SELECT count(*) FROM public.incident",
                          "UPDATE public.monitoring_source SET enabled = false",
                          "DELETE FROM public.monitoring_observation"):
            async with sessions() as session:
                with pytest.raises(DBAPIError):
                    await session.execute(text(statement))

        async with native_sessions_fixture.begin() as session:
            binding = await session.get(MonitoringSource, source)
            binding.enabled = False
        async with sessions() as session:
            assert await lookup_run(session, request) is None
            assert not (await session.scalars(select(MonitoringObservation))).all()
        with pytest.raises(ValueError):
            await verify_ingest_role(engine, request)
    finally:
        await engine.dispose()
