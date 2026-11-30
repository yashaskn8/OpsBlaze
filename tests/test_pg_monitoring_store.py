"""Exercise migrated native PostgreSQL and the authenticated monitoring API."""

from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.api import app
from backend.database import get_session
from backend.models import MonitoringObservation, MonitoringSource
from backend.monitoring_store import latest_summary, save_cycle
from backend.settings import Settings, get_settings
from test_monitoring_projection import fixture

pytestmark = [pytest.mark.integration, pytest.mark.pg_e2e, pytest.mark.asyncio]


async def test_native_monitoring_ingest_replay_and_tenant_isolation(native_sessions_fixture, monkeypatch):
    sessions = native_sessions_fixture
    tenant = "monitor-" + uuid4().hex[:16]
    other = "monitor-" + uuid4().hex[:16]
    source = "prometheus-" + uuid4().hex[:16]
    observation, cycle = fixture()
    cycle["source_id"] = source
    observation["service_evidence"]["config_sha256"] = "a" * 64
    from backend.monitoring_projection import snapshot_digest
    cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(observation)
    async with sessions() as session:
        with pytest.raises(ValueError, match="not approved"):
            await save_cycle(session, tenant, source, observation, cycle)
    async with sessions.begin() as session:
        session.add(MonitoringSource(source_id=source, tenant_id=tenant, config_sha256="a" * 64, enabled=True))
    async with sessions() as session:
        with pytest.raises(ValueError, match="not approved"):
            await save_cycle(session, other, source, observation, cycle)
    for _ in range(2):
        async with sessions() as session:
            await save_cycle(session, tenant, source, observation, cycle)
    async with sessions() as session:
        count = await session.scalar(select(func.count()).select_from(MonitoringObservation).where(
            MonitoringObservation.tenant_id == tenant, MonitoringObservation.source_id == source))
        assert count == 1
        report = await latest_summary(session, tenant, source)
        assert report.summary.decision == "REVIEW_FIRING"
        assert await latest_summary(session, other, source) is None
        assert await latest_summary(session, tenant, "other-source") is None

    cycle["triage"].update(scope="READ_ONLY_OPERATOR_TRIAGE", status="FAILED_CLOSED", decision="ABSTAIN")
    async with sessions() as session:
        with pytest.raises(ValueError, match="conflicting immutable"):
            await save_cycle(session, tenant, source, observation, cycle)

    async def session_override():
        async with sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, session_override)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: Settings(
        _env_file=None, environment="development", local_token="monitor-contract-token"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        path = "/v1/monitoring/latest"
        assert (await client.get(path, params={"source_id": source})).status_code == 422
        headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": "monitor-contract-token"}
        response = await client.get(path, params={"source_id": source}, headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["snapshot_sha256"] == cycle["snapshot_sha256"]
        assert response.json()["summary"]["decision"] == "REVIEW_FIRING"
        assert "private-service" not in response.text and "PRIVATE TRACE" not in response.text
        headers["X-Tenant-Id"] = other
        assert (await client.get(path, params={"source_id": source}, headers=headers)).status_code == 404

    async with sessions.begin() as session:
        binding = await session.get(MonitoringSource, source)
        binding.enabled = False
    async with sessions() as session:
        assert await latest_summary(session, tenant, source) is None
        await session.rollback()
        with pytest.raises(ValueError, match="not approved"):
            await save_cycle(session, tenant, source, observation, cycle)
