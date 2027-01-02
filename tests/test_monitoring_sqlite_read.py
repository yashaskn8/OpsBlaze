"""Timezone compatibility of the read projection; never enables SQLite ingest."""

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from test_monitoring_projection import fixture

from backend.api import app
from backend.database import get_session
from backend.models import MonitoringObservation, MonitoringSource
from backend.monitoring_projection import project, snapshot_digest
from backend.monitoring_store import (
    _view,
    insert_cycle,
    latest_summary,
    summary_history,
)
from backend.settings import Settings, get_settings


def test_read_view_does_not_guess_native_timezone_or_change_aware_stamp():
    raw, cycle = fixture()
    _, summary = project(raw, cycle)
    aware = datetime(2026, 12, 31, 10, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    row = SimpleNamespace(source_id="read-test", snapshot_sha256="a" * 64,
                          observed_at=aware, summary=summary.model_dump())
    assert _view(row).observed_at.isoformat() == aware.isoformat()
    assert _view(row, sqlite_read=True).observed_at.isoformat() == aware.isoformat()

    row.observed_at = aware.replace(tzinfo=None)
    with pytest.raises(ValueError, match="timezone required"):
        _view(row)
    normalized = _view(row, sqlite_read=True).observed_at
    assert normalized == row.observed_at.replace(tzinfo=UTC)
    assert row.observed_at.tzinfo is None  # no stored row mutation


@pytest.mark.asyncio
async def test_sqlite_latest_and_history_export_explicit_utc_without_enabling_ingest(sessions_fixture, monkeypatch):
    sessions = sessions_fixture
    source, tenant = "sqlite-read", "read-tenant"
    raw, cycle = fixture()
    now = datetime.now(UTC).replace(microsecond=0)
    raw["observed_at"] = (now - timedelta(seconds=20)).isoformat()
    raw["service_evidence"]["config_sha256"] = "a" * 64
    cycle["source_id"] = source
    pin = cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(raw)
    stamp, summary = project(raw, cycle)
    # Direct test arrangement of an already validated read projection only.
    async with sessions.begin() as session:
        session.add(MonitoringSource(source_id=source, tenant_id=tenant, config_sha256="a" * 64, enabled=True))
        session.add(MonitoringObservation(tenant_id=tenant, source_id=source, snapshot_sha256=pin,
            observed_at=stamp, summary=summary.model_dump(), config_sha256="a" * 64))

    async with sessions() as session:
        latest = await latest_summary(session, tenant, source)
        history = await summary_history(session, tenant, source, "1h", now=now)
        assert latest.observed_at == stamp
        assert history.observations[0].observed_at == stamp
        assert latest.snapshot_sha256 == history.observations[0].snapshot_sha256 == pin
        assert await latest_summary(session, "other-tenant", source) is None
        legacy = await session.get(MonitoringObservation, (tenant, source, pin))
        assert legacy.observed_at.tzinfo is None
        with pytest.raises(ValueError, match="native PostgreSQL required"):
            await insert_cycle(session, tenant, source, raw, cycle)

    async def session_override():
        async with sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, session_override)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: Settings(
        _env_file=None, environment="development", local_token="monitoring-read-fixture-secret"))
    headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": "monitoring-read-fixture-secret"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        latest = await client.get("/v1/monitoring/latest", params={"source_id": source}, headers=headers)
        history = await client.get("/v1/monitoring/history", params={"source_id": source}, headers=headers)
        assert latest.status_code == history.status_code == 200
        latest_stamp = latest.json()["observed_at"]
        recorded = history.json()["observations"][0]
        assert latest_stamp.endswith("Z") and recorded["observed_at"] == latest_stamp
        assert recorded["snapshot_sha256"] == latest.json()["snapshot_sha256"] == pin
        assert latest.json()["summary"]["promotion_eligible"] is False
