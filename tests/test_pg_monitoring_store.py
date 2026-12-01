"""Exercise migrated native PostgreSQL and the authenticated monitoring API."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.api import app
from backend.database import get_session
from backend.models import MonitoringObservation, MonitoringSource
from backend.monitoring_store import latest_summary, save_cycle, summary_history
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


async def test_native_history_bounds_order_and_authorization(native_sessions_fixture, monkeypatch):
    from backend.monitoring_projection import snapshot_digest

    sessions = native_sessions_fixture
    tenant = "history-" + uuid4().hex[:16]
    other = "history-" + uuid4().hex[:16]
    source = "history-" + uuid4().hex[:16]
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with sessions.begin() as session:
        session.add(MonitoringSource(source_id=source, tenant_id=tenant,
                                     config_sha256="a" * 64, enabled=True))
    pins = {}
    for offset in (-61, -60, -30, -15, 10):
        observation, cycle = fixture()
        observation["observed_at"] = (now + timedelta(minutes=offset)).isoformat()
        observation["service_evidence"]["config_sha256"] = "a" * 64
        cycle["source_id"] = source
        pin = snapshot_digest(observation)
        cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = pin
        pins[offset] = pin
        async with sessions() as session:
            await save_cycle(session, tenant, source, observation, cycle)

    async with sessions() as session:
        history = await summary_history(session, tenant, source, "1h", limit=2, now=now)
        assert history.truncated is True
        assert [r.snapshot_sha256 for r in history.observations] == [pins[-30], pins[-15]]
        history = await summary_history(session, tenant, source, "1h", now=now)
        assert history.truncated is False
        assert [r.snapshot_sha256 for r in history.observations] == [pins[-60], pins[-30], pins[-15]]
        assert not (await summary_history(session, other, source, "1h", now=now)).observations
        for bad_window, bad_limit in (("2h", 1), ("1h", 0), ("1h", 121)):
            with pytest.raises(ValueError):
                await summary_history(session, tenant, source, bad_window, limit=bad_limit, now=now)

    async def session_override():
        async with sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, session_override)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: Settings(
        _env_file=None, environment="development", local_token="monitor-contract-token"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        path = "/v1/monitoring/history"
        params = {"source_id": source, "window": "1h", "limit": 1}
        assert (await client.get(path, params=params)).status_code == 422
        headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": "monitor-contract-token"}
        response = await client.get(path, params=params, headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["truncated"] is True
        assert [r["snapshot_sha256"] for r in response.json()["observations"]] == [pins[-15]]
        assert "private-service" not in response.text and "PRIVATE TRACE" not in response.text
        assert (await client.get(path, params={**params, "limit": 121}, headers=headers)).status_code == 422
        headers["X-Tenant-Id"] = other
        response = await client.get(path, params=params, headers=headers)
        assert response.status_code == 200 and response.json()["observations"] == []

    async with sessions.begin() as session:
        binding = await session.get(MonitoringSource, source)
        binding.enabled = False
    async with sessions() as session:
        assert not (await summary_history(session, tenant, source, "7d", now=now)).observations
