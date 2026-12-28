"""Local persisted operational capability bounds and mid-call version integrity."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.models import Evidence, Incident, ProbeCall, ProbeCapability
from backend.probes import operational_gateway as gateway
from backend.probes.operational_targets import clear_operational_target_cache, get_operational_target
from test_operational_config_snapshot import _incident, _registry


@pytest.fixture
def config(tmp_path, monkeypatch):
    tenant = "scope-" + uuid4().hex[:8]
    path = _registry(tmp_path, monkeypatch, tenant)
    try:
        yield tenant, path, get_operational_target(tenant, "target")
    finally:
        clear_operational_target_cache()


async def _grant(sessions, tenant, ident, **fields):
    vals = dict(id=uuid4(), tenant_id=tenant, incident_id=ident, catalog_id="ops.health",
                catalog_version=gateway.OPS_CATALOG_VERSION, version=1,
                max_calls=2, used_calls=0, max_response_bytes=512, timeout_ms=2000,
                expires_at=datetime.now(UTC)+timedelta(minutes=5))
    vals.update(fields)
    async with sessions() as session, session.begin():
        session.add(ProbeCapability(**vals))
    return vals["id"]


@pytest.mark.parametrize("override", [
    {"catalog_version": "obsolete"},
    {"version": 0},
    {"max_calls": 0},
    {"used_calls": -1},
    {"timeout_ms": 0},
    {"timeout_ms": 1},
    {"max_response_bytes": 0},
    {"max_response_bytes": 1},
])
async def test_corrupt_or_unrepresentable_capability_never_dispatches(sessions_fixture, config, monkeypatch, override):
    tenant, _, cfg = config
    ident = await _incident(sessions_fixture, tenant)
    cap_id = await _grant(sessions_fixture, tenant, ident, **override)
    seen = []
    async def collect(*args):
        seen.append(args)
        return {"kind":"service_health","services":{"svc":{"s":"H"}}}, "VALID", args[3]
    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    result = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    assert result.outcome == "DENIED" and result.evidence_id is None and result.excerpt == ""
    replay = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    assert replay == result and seen == []
    async with sessions_fixture() as session:
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 0
        cap = await session.get(ProbeCapability, cap_id)
        assert cap.used_calls == override.get("used_calls", 0)
        assert (await session.get(Incident, ident)).probe_used == 1


async def test_capability_version_changed_during_collection_is_non_authoritative(sessions_fixture, config, monkeypatch):
    tenant, _, cfg = config
    ident = await _incident(sessions_fixture, tenant)
    cap_id = await _grant(sessions_fixture, tenant, ident)
    async def collect(*args):
        async with sessions_fixture() as session, session.begin():
            cap = await session.get(ProbeCapability, cap_id)
            cap.version += 1
        return {"kind":"service_health","services":{"svc":{"s":"H"}}}, "VALID", args[3]
    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    result = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    assert result.outcome == "UNAVAILABLE" and '"AUTHORITY_REVOKED"' in result.excerpt
    async with sessions_fixture() as session:
        assert (await session.get(Evidence, result.evidence_id)).validity == "INVALID"


async def test_valid_restricted_capability_and_idempotency_remain(sessions_fixture, config, monkeypatch):
    tenant, _, cfg = config
    ident = await _incident(sessions_fixture, tenant)
    cap_id = await _grant(sessions_fixture, tenant, ident, max_response_bytes=256, timeout_ms=600)
    seen = []
    async def collect(*args):
        seen.append(args[4])
        return {"kind":"service_health","services":{"svc":{"s":"H"}}}, "VALID", args[3]
    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    first = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    second = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    assert first == second and first.outcome == "OK" and seen == [600]
    assert len(first.excerpt.encode()) <= 256
    async with sessions_fixture() as session:
        assert (await session.get(ProbeCapability, cap_id)).used_calls == 1
        assert await session.scalar(select(func.count()).select_from(ProbeCall)) == 1
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 1
