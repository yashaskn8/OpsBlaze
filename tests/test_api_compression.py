"""Tests for SSE-safe GZip compression middleware and security header preservation."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

import backend.events as events_mod
from backend.api import app
from backend.database import get_session
from backend.settings import Settings, get_settings

TOKEN = "test-compression-token"


def _headers(tenant: str, **extra: str) -> dict[str, str]:
    return {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": TOKEN, **extra}


@pytest.mark.asyncio
async def test_gzip_compresses_large_json_preserves_small_and_bypasses_sse(
    sessions_fixture: async_sessionmaker, monkeypatch: pytest.MonkeyPatch,
):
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
            base_url="http://testserver",
        ) as client:
            # 1. Small response (<1024 B) stays uncompressed even with Accept-Encoding: gzip
            small = await client.get(
                "/v1/auth/me", headers=_headers("gzip-t", **{"Accept-Encoding": "gzip"}),
            )
            assert small.status_code == 200
            assert "content-encoding" not in small.headers
            assert small.headers["x-content-type-options"] == "nosniff"
            assert small.headers["x-frame-options"] == "DENY"
            assert small.headers["cache-control"] == "no-store"

            # Admit 10 incidents so /v1/incidents response exceeds 1024 bytes
            inc_id = None
            for i in range(10):
                created = await client.post(
                    "/v1/incidents",
                    headers=_headers("gzip-t", **{"Idempotency-Key": f"gzip-{i}"}),
                    json={"target_id": f"svc-{i}"},
                )
                assert created.status_code == 202
                inc_id = created.json()["id"]

            # 2. Large JSON response (>=1024 B) is gzip-compressed with security headers intact
            large = await client.get(
                "/v1/incidents?limit=20",
                headers=_headers("gzip-t", **{"Accept-Encoding": "gzip"}),
            )
            assert large.status_code == 200
            assert large.headers.get("content-encoding") == "gzip"
            assert "accept-encoding" in large.headers.get("vary", "").lower()
            assert large.headers["x-content-type-options"] == "nosniff"
            assert large.headers["x-frame-options"] == "DENY"
            assert large.headers["referrer-policy"] == "no-referrer"
            assert "content-security-policy" in large.headers
            assert large.headers["cache-control"] == "no-store"
            assert len(large.json()) == 10

            # 3. SSE /stream bypasses compression and streams frames unbuffered
            async def _fake_stream(*_args, **_kwargs):
                yield "id: 1\nevent: ADMITTED\ndata: {\"ok\":true}\n\n"
                yield ": keepalive\n\n"

            monkeypatch.setattr(events_mod, "stream_incident_events", _fake_stream)

            for accept_hdr in (
                {"Accept-Encoding": "gzip", "Accept": "text/event-stream"},
                {"Accept-Encoding": "gzip"},
            ):
                async with client.stream(
                    "GET",
                    f"/v1/incidents/{inc_id}/stream?after_id=0",
                    headers=_headers("gzip-t", **accept_hdr),
                ) as sse:
                    assert sse.status_code == 200
                    assert sse.headers["content-type"].startswith("text/event-stream")
                    assert "content-encoding" not in sse.headers
                    assert sse.headers["cache-control"] == "no-cache, no-transform"
                    body = (await sse.aread()).decode("utf-8")
                    assert "event: ADMITTED" in body
                    assert ": keepalive" in body
    finally:
        app.dependency_overrides.clear()
