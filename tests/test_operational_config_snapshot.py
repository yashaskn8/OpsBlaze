"""The operational gateway binds local collection to exact registered configuration."""
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_defensive_runtime_hardening import _write_reg

from backend.models import Evidence, Incident, ProbeCall
from backend.probes import operational_gateway as gateway
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_targets import clear_operational_target_cache, get_operational_target
from backend.schemas import IncidentCreate
from backend.services import admit_incident


def _registry(tmp_path, monkeypatch, tenant):
    reg = _write_reg(tmp_path, [{
        "tenant_id": tenant, "target_id": "target",
        "health_endpoints": {"svc": "http://127.0.0.1:1/registered"},
    }])
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
    clear_operational_target_cache()
    return reg


async def _incident(sessions, tenant):
    async with sessions() as session:
        return (await admit_incident(session, tenant, uuid4().hex, IncidentCreate(target_id="target"))).id


@pytest.fixture
def config(tmp_path, monkeypatch):
    tenant = "scope-" + uuid4().hex[:8]
    path = _registry(tmp_path, monkeypatch, tenant)
    try:
        yield tenant, path, get_operational_target(tenant, "target")
    finally:
        clear_operational_target_cache()


def test_returned_registry_configuration_cannot_mutate_cached_authority(config):
    tenant, _, cfg = config
    cfg.health_endpoints["svc"] = "http://127.0.0.1:1/never-invoked"
    fresh = get_operational_target(tenant, "target")
    assert fresh.health_endpoints == {"svc": "http://127.0.0.1:1/registered"}
    assert fresh.revision == cfg.revision


async def test_same_revision_with_different_fields_denied_before_collection(sessions_fixture, config, monkeypatch):
    tenant, _, cfg = config
    ident = await _incident(sessions_fixture, tenant)
    different = replace(cfg, health_endpoints={"svc": "http://127.0.0.1:1/never-invoked"})
    invoked = []
    async def collect(*args):
        invoked.append(args)
        return {"kind": "service_health", "services": {}}, "VALID", args[3]
    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    with pytest.raises(ProbeDenied, match="registration changed"):
        await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", different)
    assert invoked == []
    async with sessions_fixture() as session:
        assert await session.scalar(select(func.count()).select_from(ProbeCall)) == 0
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 0
        assert (await session.get(Incident, ident)).probe_used == 0


async def test_caller_mutation_after_reserve_does_not_change_collection_snapshot(sessions_fixture, config, monkeypatch):
    tenant, _, cfg = config
    ident = await _incident(sessions_fixture, tenant)
    seen = []
    reserve = gateway._reserve
    async def reserve_then_mutate(*args, **kwargs):
        result = await reserve(*args, **kwargs)
        cfg.health_endpoints["svc"] = "http://127.0.0.1:1/never-invoked"
        return result
    async def collect(*args):
        seen.append(dict(args[2].health_endpoints))
        return {"kind": "service_health", "services": {"svc": {"s": "H"}}}, "VALID", args[3]
    monkeypatch.setattr(gateway, "_reserve", reserve_then_mutate)
    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    result = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    assert result.outcome == "OK"
    assert seen == [{"svc": "http://127.0.0.1:1/registered"}]
    assert get_operational_target(tenant, "target").health_endpoints == seen[0]


async def test_registered_unchanged_snapshot_retains_idempotent_receipt(sessions_fixture, config, monkeypatch):
    tenant, _, cfg = config
    ident = await _incident(sessions_fixture, tenant)
    seen = []
    async def collect(*args):
        seen.append(dict(args[2].health_endpoints))
        return {"kind": "service_health", "services": {"svc": {"s": "H"}}}, "VALID", args[3]
    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    first = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    second = await gateway.invoke_operational_probe(sessions_fixture, tenant, ident, 1, "ops.health", cfg)
    assert first.evidence_id == second.evidence_id and first.outcome == second.outcome == "OK"
    assert seen == [{"svc": "http://127.0.0.1:1/registered"}]


async def test_publish_same_revision_other_fields_marks_unavailable(sessions_fixture, config):
    tenant, _, cfg = config
    ident = await _incident(sessions_fixture, tenant)
    now = datetime.now(UTC)
    reservation = await gateway._reserve(sessions_fixture, tenant, ident, 1, "ops.health", cfg, now)
    unapproved = replace(cfg, health_endpoints={"svc": "http://127.0.0.1:1/never-invoked"})
    result = await gateway._publish(
        sessions_fixture, tenant, ident, reservation, "ops.health", unapproved,
        {"kind": "service_health", "services": {"svc": {"s": "H"}}}, "VALID", now, now,
    )
    assert result.outcome == "UNAVAILABLE" and '"TARGET_CHANGED"' in result.excerpt
    async with sessions_fixture() as session:
        evidence = await session.get(Evidence, result.evidence_id)
        assert evidence.validity == "INVALID"
