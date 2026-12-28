"""Operational producer boundary: prove absent/malformed evidence is never authoritative."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from backend.models import Evidence, ProbeCall
from backend.probes import operational_gateway as gateway
from backend.probes.bounded_http import BoundedResponse
from backend.probes.operational_targets import (
    OperationalTargetConfig,
    RuntimeDiagnosticsSource,
    get_operational_target,
    clear_operational_target_cache,
)
from backend.settings import get_settings
from test_operational_config_snapshot import _incident, _registry

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
LOCAL = "http://127.0.0.1:1/"
BASE = OperationalTargetConfig(
    tenant_id="test", target_id="owned", service_archetype="service", revision="r-test",
    services=("api",), health_endpoints={"api": LOCAL+"health"}, dependencies=(),
    config_endpoint=LOCAL+"config", resources_endpoint=LOCAL+"resources", logs_endpoint=LOCAL+"logs",
    runtime_diagnostics=RuntimeDiagnosticsSource("api", LOCAL+"runtime", "sqlite", None),
)


@pytest.mark.parametrize("catalog, body, reason", [
    ("ops.config", {"service":"other","change_detected":True,"config_mismatch":False}, "SERVICE_NOT_AUTHORIZED"),
    ("ops.config", {"service":"api","change_detected":1,"config_mismatch":False}, "MALFORMED"),
    ("ops.config", {"service":"api","change_detected":True,"config_mismatch":False,"change_type":3}, "MALFORMED"),
    ("ops.config", {"service":"api","change_detected":True,"config_mismatch":False,"changed_at":"bad"}, "INVALID_TIMESTAMP"),
    ("ops.config", {"service":"api","change_detected":True,"config_mismatch":False,"observed_at":"bad"}, "INVALID_TIMESTAMP"),
    ("ops.resources", {"service":"api"}, "NO_MEASUREMENTS"),
    ("ops.resources", {"service":"api","cpu_utilization":1.2}, "MALFORMED"),
    ("ops.resources", {"service":"api","queue_depth":2.5}, "MALFORMED"),
    ("ops.resources", {"service":"api","queue_depth":True}, "MALFORMED"),
    ("ops.resources", {"service":"api","queue_depth":2**53 + 1}, "MALFORMED"),
    ("ops.logs", {"service":"api","entries":[{}]}, "MALFORMED"),
    ("ops.logs", {"service":"api","entries":[{"level":"invented"}]}, "MALFORMED"),
    ("ops.logs", {"service":"api","entries":[{"level":3}]}, "MALFORMED"),
    ("ops.logs", {"service":"api","entries":[{"level":"ERROR"},{"level":"unknown"}]}, "MALFORMED"),
    ("ops.logs", {"service":"api","entries":["broken"]}, "MALFORMED"),
    ("ops.logs", {"service":"api","entries":[{"level":"error","timestamp":"bad"}]}, "INVALID_TIMESTAMP"),
    ("ops.runtime", {"service":"other","process_running":True,"observed_at":NOW.isoformat()}, "SERVICE_NOT_AUTHORIZED"),
    ("ops.runtime", {"service":"api","process_running":True,"observed_at":"bad"}, "INVALID_TIMESTAMP"),
    ("ops.runtime", {"service":"api","process_running":None,"schema_present":None,"observed_at":NOW.isoformat()}, "MALFORMED"),
    ("ops.runtime", {"service":"api","process_running":"yes","observed_at":NOW.isoformat()}, "MALFORMED"),
])
async def test_invalid_payloads_are_unavailable(sessions_fixture, monkeypatch, catalog, body, reason):
    async def transport(url, **kwargs):
        assert url.startswith(LOCAL)
        return BoundedResponse(200, body, None)
    monkeypatch.setattr(gateway, "fetch_bounded_json", transport)
    payload, validity, observed = await gateway._collect_operational_payload(
        sessions_fixture, catalog, BASE, NOW, 1000,
    )
    assert validity == "INVALID" and payload["status"] == "UNAVAILABLE" and payload["why"] == reason
    assert observed == NOW


@pytest.mark.parametrize("catalog,cfg,response,reason", [
    ("ops.config", replace(BASE, config_endpoint=None), None, "NOT_CONFIGURED"),
    ("ops.runtime", replace(BASE, runtime_diagnostics=None), None, "NOT_CONFIGURED"),
    ("ops.logs", BASE, BoundedResponse(None, None, "TIMEOUT"), "TIMEOUT"),
    ("ops.resources", BASE, BoundedResponse(503, {"service":"api"}, None), "UNEXPECTED_STATUS"),
    ("ops.runtime", BASE, BoundedResponse(200, None, "MALFORMED"), "MALFORMED"),
])
async def test_missing_sources_and_bad_transport_do_not_fabricate_observations(sessions_fixture, monkeypatch, catalog,cfg,response,reason):
    async def transport(url, **kwargs):
        assert response is not None
        return response
    monkeypatch.setattr(gateway, "fetch_bounded_json", transport)
    payload, validity, observed = await gateway._collect_operational_payload(sessions_fixture,catalog,cfg,NOW,1000)
    assert validity == "INVALID" and payload["why"] == reason and observed == NOW


@pytest.mark.parametrize("catalog,body,expected", [
    ("ops.config", {"service":"api","change_detected":True,"config_mismatch":False,"changed_at":(NOW-timedelta(seconds=10)).isoformat()}, {"changed":True,"mismatch":False,"ca":(NOW-timedelta(seconds=10)).isoformat()}),
    ("ops.resources", {"service":"api","queue_depth":50.0}, {"qd":50,"sat":True}),
    ("ops.logs", {"service":"api","entries":[{"level":"ERROR","category":"overload","timestamp":(NOW-timedelta(seconds=10)).isoformat()},{"level":"INFO"}]}, {"errors":1,"total":2,"ratio":0.5,"cats":{"overload":1},"ft":(NOW-timedelta(seconds=10)).isoformat()}),
    ("ops.logs", {"service":"api","entries":[]}, {"errors":0,"total":0,"ratio":0.0}),
    ("ops.logs", {"service":"api","entries":[{"level":"emergency"},{"level":"warning"}]}, {"errors":1,"total":2,"ratio":0.5}),
    ("ops.runtime", {"service":"api","process_running":False,"schema_present":True,"observed_at":NOW.isoformat()}, {"process_running":False,"schema_present":True,"database_engine":"sqlite"}),
])
async def test_valid_measured_payloads_retain_exact_evidence(sessions_fixture, monkeypatch, catalog, body, expected):
    async def transport(*args,**kwargs):
        return BoundedResponse(200,body,None)
    monkeypatch.setattr(gateway,"fetch_bounded_json",transport)
    payload, validity, observed = await gateway._collect_operational_payload(sessions_fixture,catalog,BASE,NOW,1000)
    assert validity == "VALID" and observed == NOW
    assert {k:payload[k] for k in expected} == expected


async def test_postgres_missing_source_and_credential_fail_closed(sessions_fixture, monkeypatch):
    monkeypatch.delenv("OPSBLAZE_OPS_PG_FIXTURE", raising=False)
    missing = replace(BASE, postgres_service="pg",postgres_database="owned",postgres_dsn_env="OPSBLAZE_OPS_PG_FIXTURE")
    for cfg, reason in ((BASE,"NOT_CONFIGURED"),(missing,"NO_CREDENTIAL")):
        payload, valid, observed = await gateway._collect_operational_payload(sessions_fixture,"ops.postgres",cfg,NOW,1000)
        assert valid == "INVALID" and payload["why"] == reason and observed == NOW


@pytest.mark.pg_e2e
async def test_native_gateway_postgres_observation_is_bound_to_actual_local_database(native_sessions_fixture, monkeypatch):
    url = get_settings().database_url
    # Native fixture starts or uses a disposable migrated local cluster; the
    # database identity derives from the fixture's configured connection.
    db = make_url(url).database
    cfg = replace(BASE, postgres_service="pg",postgres_database=db,postgres_control_plane=True)
    payload, validity, observed = await gateway._collect_operational_payload(native_sessions_fixture,"ops.postgres",cfg,NOW,2000)
    assert validity == "VALID" and observed == NOW and payload["service"] == "pg"
    assert payload["sc"] == "shared_cluster" and payload["lw"] >= 0 and payload["ug"] >= 0
    other = replace(cfg, postgres_database="not-the-disposable-fixture")
    rejected, rvalid, _ = await gateway._collect_operational_payload(native_sessions_fixture,"ops.postgres",other,NOW,2000)
    assert rvalid == "INVALID" and rejected["status"] == "UNAVAILABLE"
    # Separate registered DSN env route points only at the same authorized
    # local test cluster; verify its temporary engine disposes normally.
    monkeypatch.setenv("OPSBLAZE_OPS_PG_FIXTURE",url)
    via_env = replace(cfg,postgres_control_plane=False,postgres_dsn_env="OPSBLAZE_OPS_PG_FIXTURE")
    p, v, _ = await gateway._collect_operational_payload(native_sessions_fixture,"ops.postgres",via_env,NOW,2000)
    assert v == "VALID" and p["service"] == "pg"


async def test_explicit_cancellation_publishes_one_invalid_receipt(sessions_fixture,tmp_path,monkeypatch):
    import asyncio
    tenant = "cancel-"+uuid4().hex[:8]
    _registry(tmp_path,monkeypatch,tenant)
    try:
        ident=await _incident(sessions_fixture,tenant)
        cfg=get_operational_target(tenant,"target")
        started=asyncio.Event()
        async def blocked(*args):
            started.set()
            await asyncio.Event().wait()
        monkeypatch.setattr(gateway,"_collect_operational_payload",blocked)
        task=asyncio.create_task(gateway.invoke_operational_probe(sessions_fixture,tenant,ident,1,"ops.health",cfg))
        await asyncio.wait_for(started.wait(),2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        replay=await gateway.invoke_operational_probe(sessions_fixture,tenant,ident,1,"ops.health",cfg)
        assert replay.outcome=="UNAVAILABLE" and '"CANCELLED"' in replay.excerpt
        async with sessions_fixture() as session:
            assert await session.scalar(select(func.count()).select_from(ProbeCall))==1
            evidence=await session.get(Evidence,replay.evidence_id)
            assert evidence.validity=="INVALID"
            assert await session.scalar(select(func.count()).select_from(Evidence))==1
    finally:
        clear_operational_target_cache()
