"""OpenAPI schema, fail-closed auth, and HTTP security header contract tests."""

from collections.abc import AsyncIterator
from uuid import uuid4

from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
import pytest

from backend.api import app
from backend.database import get_session
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings, get_settings

TOKEN = "contract-op-token"


@pytest.fixture
async def contract_client(sessions_fixture) -> AsyncIterator[AsyncClient]:
    async def session_override():
        async with sessions_fixture() as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        local_token=TOKEN,
        environment="development",
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://contracttest",
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def test_openapi_schema_is_valid_and_covers_v1_routes():
    spec = app.openapi()
    assert spec["openapi"].startswith("3.")
    paths = spec["paths"]
    v1_paths = {
        route.path
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith("/v1/")
    }
    assert v1_paths <= set(paths.keys())
    assert len(spec["components"]["schemas"]) >= 3


@pytest.mark.asyncio
async def test_unauthenticated_v1_endpoints_fail_closed(contract_client: AsyncClient):
    sample_id = str(uuid4())
    for method, path in (
        ("GET", "/v1/auth/me"),
        ("GET", "/v1/incidents"),
        ("GET", "/v1/operations/incidents"),
        ("GET", f"/v1/operations/incidents/{sample_id}"),
        ("GET", f"/v1/incidents/{sample_id}"),
        ("GET", f"/v1/incidents/{sample_id}/evidence"),
        ("GET", f"/v1/incidents/{sample_id}/evidence/lifecycle"),
        ("POST", "/v1/incidents"),
    ):
        res = await contract_client.request(method, path)
        assert res.status_code in {401, 403, 422}, (method, path, res.status_code)


@pytest.mark.asyncio
async def test_http_security_headers_and_sse_cache_control(
    contract_client: AsyncClient, sessions_fixture,
):
    async with sessions_fixture() as session:
        inc = await admit_incident(
            session, "sec-t", "sec-key-1", IncidentCreate(target_id="checkout"),
        )
    hdrs = {"X-Tenant-Id": "sec-t", "X-OpsBlaze-Token": TOKEN}
    for path in (
        "/v1/health/ready",
        "/v1/auth/me",
        "/v1/incidents",
        f"/v1/incidents/{inc.id}/evidence",
    ):
        res = await contract_client.get(path, headers=hdrs)
        assert res.headers.get("X-Content-Type-Options") == "nosniff", path
        assert res.headers.get("X-Frame-Options") == "DENY", path
        assert res.headers.get("Referrer-Policy") == "no-referrer", path
        assert res.headers.get("Cache-Control") == "no-store", path
        directives = set(res.headers["content-security-policy"].split("; "))
        assert {"default-src 'self'", "object-src 'none'", "frame-ancestors 'none'", "base-uri 'none'"} <= directives
        assert "strict-transport-security" not in res.headers


@pytest.mark.asyncio
async def test_docs_keep_interactive_assets_and_hash_inline_scripts():
    import base64
    import hashlib
    import re

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        for path in ("/docs", "/docs/oauth2-redirect", "/redoc"):
            response = await client.get(path)
            assert response.status_code == 200
            assert response.headers["strict-transport-security"] == "max-age=31536000"
            policy = response.headers["content-security-policy"]
            assert ("worker-src blob:" in policy) is (path == "/redoc")
            assert ("https://cdn.redoc.ly/redoc/logo-mini.svg" in policy) is (path == "/redoc")
            scripts = re.findall(rb"<script>(.*?)</script>", response.content, flags=re.S)
            for script in scripts:
                digest = base64.b64encode(hashlib.sha256(script).digest()).decode("ascii")
                assert f"'sha256-{digest}'" in policy
            script_policy = next(
                (directive for directive in policy.split("; ") if directive.startswith("script-src ")),
                "",
            )
            assert "'unsafe-inline'" not in script_policy
        assert "/openapi.json" in (await client.get("/docs")).text


@pytest.mark.asyncio
async def test_security_headers_cover_error_responses(monkeypatch):
    monkeypatch.setattr(app.router, "routes", app.router.routes.copy())

    @app.get("/v1/security-header-fixture", include_in_schema=False)
    async def fail():
        raise RuntimeError("disposable error response fixture")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for path, status in (("/v1/nonexistent", 404), ("/v1/security-header-fixture", 500)):
            response = await client.get(path)
            assert response.status_code == status
            assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["cache-control"] == "no-store"


def test_browser_policy_allows_only_the_configured_https_issuer_origin():
    from backend.docs_ui import CONTENT_POLICY, browser_content_policy

    configured = browser_content_policy("https://idp.example.test:8443/realm")
    assert "connect-src 'self' https://idp.example.test:8443" in configured
    assert "/realm" not in configured
    assert browser_content_policy("http://idp.example.test") == CONTENT_POLICY


@pytest.mark.asyncio
async def test_incident_command_metrics_and_isolation(contract_client, sessions_fixture):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import update
    from backend.models import Incident

    now = datetime.now(timezone.utc)
    async with sessions_fixture() as session:
        first = await admit_incident(session, "command-t", "command-1", IncidentCreate(target_id="db%primary"))
        first_id = first.id
        second = await admit_incident(session, "command-t", "command-2", IncidentCreate(target_id="worker"))
        second_id = second.id
        foreign = await admit_incident(session, "command-other", "command-3", IncidentCreate(target_id="private"))
        foreign_id = foreign.id
        await session.execute(update(Incident).where(Incident.id == first_id).values(
            status_projection="INVESTIGATING", created_at=now-timedelta(minutes=10),
            phase_entered_at=now-timedelta(minutes=5)))
        await session.execute(update(Incident).where(Incident.id == second_id).values(
            status_projection="VERIFIED", created_at=now-timedelta(days=2),
            phase_entered_at=now-timedelta(hours=1)))
        await session.commit()
    path = "/v1/operations/incidents"
    headers = {"X-Tenant-Id": "command-t", "X-OpsBlaze-Token": TOKEN}
    response = await contract_client.get(path, params={"window": "all", "status": "ACTIVE"}, headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["counts"] == {"total": 2, "active": 1, "review_acknowledged": 0,
                              "investigating": 1, "acknowledged_active": 0, "awaiting_approval": 0, "verified_24h": 1}
    assert [item["id"] for item in data["rows"]] == [str(first_id)]
    assert data["active_target_groups"] == [{"target": "db%primary", "count": 1}]
    assert response.headers["cache-control"] == "no-store"
    response = await contract_client.get(path, params={"window": "all", "query": "%"}, headers=headers)
    assert [item["id"] for item in response.json()["rows"]] == [str(first_id)]
    response = await contract_client.get(path, params={"window": "all", "limit": 1}, headers=headers)
    assert response.json()["truncated"] is True
    response = await contract_client.get(path, params={"window": "1h", "status": "VERIFIED"}, headers=headers)
    assert response.json()["rows"] == []
    assert response.json()["counts"]["verified_24h"] == 1
    for params in ({"limit": 51}, {"window": "bad"}, {"status": "UNKNOWN"}, {"query": "x"*257}):
        assert (await contract_client.get(path, params=params, headers=headers)).status_code == 422
    detail = await contract_client.get(f"{path}/{first_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["incident_id"] == str(first_id)
    assert detail.json()["evidence_count"] == 0
    assert detail.json()["plan"] is None
    assert (await contract_client.get(f"{path}/{foreign_id}", headers=headers)).status_code == 404

    edit_path = f"{path}/{first_id}/coordination"
    edit = {"severity": "SEV1", "owner_team": "Platform SRE", "ack_target_minutes": 15,
            "resolve_target_minutes": 120, "acknowledge": True}
    assert (await contract_client.put(edit_path, json=edit)).status_code in (401, 403, 422)
    assert (await contract_client.put(edit_path, json=edit, headers=headers)).status_code == 422
    edit_headers = {**headers, "If-Match": "0"}
    saved = await contract_client.put(edit_path, json=edit, headers=edit_headers)
    assert saved.status_code == 200
    assert saved.json()["revision"] == 1 and saved.json()["ack_target"]["state"] == "MET"
    assert (await contract_client.put(edit_path, json=edit, headers=edit_headers)).status_code == 409
    assert (await contract_client.put(f"{path}/{foreign_id}/coordination", json=edit, headers=edit_headers)).status_code == 404
    assert (await contract_client.put(f"{path}/{second_id}/coordination", json=edit, headers=edit_headers)).status_code == 409
    response = await contract_client.get(path, params={"window": "all", "severity": "SEV1", "owner": "Platform"}, headers=headers)
    assert response.json()["counts"]["acknowledged_active"] == 1
    assert [item["id"] for item in response.json()["rows"]] == [str(first_id)]
    assert response.json()["rows"][0]["coordination"]["owner_team"] == "Platform SRE"
    detail = await contract_client.get(f"{path}/{first_id}", headers=headers)
    assert detail.json()["coordination_history"][0]["revision"] == 1
    assert (await contract_client.put(edit_path, json={**edit, "ack_target_minutes": 500}, headers={**headers, "If-Match": "1"})).status_code == 422
