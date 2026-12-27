"""Authenticated read-only security pipeline HTTP API regression tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api import app
from backend.security_rca import graph_pin
from backend.settings import Settings, get_settings

TOKEN = "sec-router-op-token"


@pytest.fixture
async def sec_client() -> AsyncIterator[AsyncClient]:
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        local_token=TOKEN,
        environment="development",
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://sectest",
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_security_routes_fail_closed_without_auth(sec_client: AsyncClient) -> None:
    for method, path in (
        ("GET", "/v1/security/connectors"),
        ("POST", "/v1/security/analyze"),
        ("POST", "/v1/security/forecast"),
    ):
        res = await sec_client.request(method, path)
        assert res.status_code in {401, 403, 422}, (method, path, res.status_code)


@pytest.mark.asyncio
async def test_security_connectors_and_forecast_endpoints(sec_client: AsyncClient) -> None:
    hdrs = {"X-Tenant-Id": "t-sec", "X-OpsBlaze-Token": TOKEN}
    r_conn = await sec_client.get("/v1/security/connectors", headers=hdrs)
    assert r_conn.status_code == 200
    body = r_conn.json()
    assert body["tenant_id"] == "t-sec"
    assert body["effect_authorized"] is False
    assert {"zeek_conn", "suricata_eve", "netflow", "idp_audit", "edr_alert", "k8s_cloud_audit"} <= set(body["connectors"])

    r_fc = await sec_client.post(
        "/v1/security/forecast",
        headers=hdrs,
        json={"values": [10.0 + 0.8 * i for i in range(40)], "horizons": [1, 3]},
    )
    assert r_fc.status_code == 200
    fc = r_fc.json()
    assert fc["effect_authorized"] is False
    assert fc["forecast"]["state"] == "empirical"
    assert fc["forecast"]["selected_method"] == "holt_damped"


@pytest.mark.asyncio
async def test_security_analyze_rejects_cross_tenant_and_bad_graph_pin(sec_client: AsyncClient) -> None:
    hdrs = {"X-Tenant-Id": "t-sec", "X-OpsBlaze-Token": TOKEN}
    now = datetime(2026, 4, 18, 12, 0, tzinfo=UTC)
    cross_tenant_event = {
        "version": 2,
        "tenant": "other-tenant",
        "source": "fw",
        "event_id": "e1",
        "asset": "edge",
        "kind": "firewall",
        "observed": (now - timedelta(seconds=10)).isoformat(),
        "action": "deny",
        "outcome": "failure",
    }
    r_cross = await sec_client.post(
        "/v1/security/analyze",
        headers=hdrs,
        json={"events": [cross_tenant_event], "as_of": now.isoformat()},
    )
    assert r_cross.status_code == 403

    own_event = dict(cross_tenant_event, tenant="t-sec")
    r_bad_pin = await sec_client.post(
        "/v1/security/analyze",
        headers=hdrs,
        json={
            "events": [own_event],
            "as_of": now.isoformat(),
            "graph": {"edges": [["api", "db"]], "expected_pin": "0" * 64},
        },
    )
    assert r_bad_pin.status_code == 422

    edges = [("api", "db")]
    r_ok = await sec_client.post(
        "/v1/security/analyze",
        headers=hdrs,
        json={
            "events": [own_event],
            "as_of": now.isoformat(),
            "graph": {"edges": [["api", "db"]], "expected_pin": graph_pin("t-sec", edges)},
        },
    )
    assert r_ok.status_code == 200
    out = r_ok.json()
    assert out["effect_authorized"] is False
    assert out["promotion_eligible"] is False
    assert "incident_correlation" in out
    assert "category_counts" in out


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"values": [1e308, -1e308] * 35}, {"values": [True] * 40},
    {"values": [1.0] * 40, "upper_bound": True}, {"values": [1.0] * 40, "horizons": []},
])
async def test_forecast_http_rejects_non_operational_or_coerced_numbers(sec_client, payload):
    headers = {"X-Tenant-Id": "t-sec", "X-OpsBlaze-Token": TOKEN}
    response = await sec_client.post("/v1/security/forecast", headers=headers, json=payload)
    assert response.status_code == 422
