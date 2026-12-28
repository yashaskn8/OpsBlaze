"""Additional owned collector output and lifecycle contracts; no external I/O."""

from __future__ import annotations

import httpx
import pytest

import backend.live_collector as c
from tests.test_live_collector_defensive_contracts import BASE, NOW, mock_http


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "org",
    [httpx.ReadTimeout("owned timeout"), (503, {}), (404, {"message": "not found"})],
)
async def test_grafana_ambiguous_org_probe_not_confirmed_database_failure(
    monkeypatch, org
):
    calls = mock_http(
        monkeypatch, {"/api/health": (200, {"database": "ok"}), "/api/org": org}
    )
    state = c.CollectorState()
    events, snap = await c.collect_grafana_observations(
        BASE,
        tenant="t",
        source="gf",
        state=state,
        auth=("fixture", "secret"),
        datasource_uids={"ds": "uid"},
        now=NOW,
    )
    assert snap["collector_status"] == "INCOMPLETE_HEALTH"
    assert snap["database_status"] is None and "gf" not in state.last_success_by_source
    assert not any(e.asset == "grafana-postgres" for e in events)
    assert len(calls) == 2 and all(e.outcome != "success" for e in events)


@pytest.mark.asyncio
async def test_keycloak_unknown_db_status_and_unavailable_jwks_not_health(monkeypatch):
    mock_http(
        monkeypatch,
        {
            "/health/ready": (
                200,
                {"status": "UP", "checks": [{"name": "database", "status": "UNKNOWN"}]},
            ),
            "/realms/test/.well-known/openid-configuration": (
                200,
                {"issuer": "fixture"},
            ),
            "/realms/test/protocol/openid-connect/certs": (503, {}),
        },
    )
    state = c.CollectorState()
    ev, snap = await c.collect_keycloak_observations(
        BASE, BASE, realm="test", tenant="t", source="kc", state=state, now=NOW
    )
    assert not any(e.asset == "keycloak-postgres" for e in ev)
    assert any(e.asset == "keycloak-server" and e.outcome == "failure" for e in ev)
    assert snap["jwks_keys"] is None and snap["collector_status"] == "INCOMPLETE_HEALTH"
    assert "kc" not in state.last_success_by_source
