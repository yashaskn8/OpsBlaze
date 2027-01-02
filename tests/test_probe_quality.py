"""Read-only probe evidence, integrity and isolation under measurement faults."""

import asyncio
import ssl
import threading
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from test_defensive_runtime_hardening import _start_server

from backend.probes import bounded_http as transport
from backend.probes import read_only_collectors as collectors


@pytest.mark.asyncio
async def test_invalid_signals_cannot_be_decoded_as_a_healthy_service():
    bodies = [
        b'{"healthy":false,"healthy":true}',
        b'{"healthy":true,"sample":1e999}',
        b'{"healthy":true,"nested":{"v":0,"v":1}}',
        b'{"healthy":true,"value":NaN}',
        rb'{"healthy":true,"version":"\ud800"}',
        rb'{"healthy":true,"object":{"\udfff":0}}',
        b'{"healthy":true,"details":' + b"[" * 80 + b"]" * 80 + b"}",
    ]
    server, port = _start_server({f"/{i}": (200, b) for i, b in enumerate(bodies)})
    try:
        for i in range(len(bodies)):
            evidence = await collectors.collect_http_health(
                "app", f"http://127.0.0.1:{port}/{i}"
            )
            assert evidence.availability == "UNAVAILABLE"
            assert evidence.payload["reason"] == "MALFORMED"
            assert evidence.verify_integrity()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "body",
    [
        {"healthy": "false", "status": "ok"},
        {"healthy": True, "status": "unknown"},
        {"healthy": True, "status": 503},
        {"healthy": False, "status": None},
        {"healthy": 1, "status": "down"},
    ],
)
def test_invalid_second_health_field_cannot_be_ignored(body):
    assert collectors.classify_health(200, body) == ("UNKNOWN", "INVALID_HEALTH")
    assert collectors.classify_health(503, body) == ("DEGRADED", None)


def test_consistent_health_fields_and_unicode_remain_usable():
    assert collectors.classify_health(200, {"healthy": True, "status": "UP"}) == (
        "HEALTHY",
        None,
    )
    assert collectors.classify_health(200, {"healthy": False, "status": "UP"}) == (
        "UNKNOWN",
        "CONFLICTING_HEALTH",
    )
    assert transport.strict_json_loads(r'{"emoji":"\ud83d\ude09"}') == {"emoji": "😉"}


@pytest.mark.asyncio
async def test_local_timeout_is_missing_evidence_not_an_unreachable_target(monkeypatch):
    monkeypatch.setattr(
        collectors,
        "fetch_bounded_json",
        AsyncMock(
            return_value=transport.BoundedResponse(
                None, None, "TIMEOUT", "transport_setup"
            )
        ),
    )
    result = await collectors.collect_http_health("test", "https://unused.invalid")
    assert result.availability == "UNAVAILABLE"
    assert "health_state" not in result.payload


@pytest.mark.asyncio
async def test_tls_setup_is_once_off_loop_and_clients_are_separate(monkeypatch):
    boot = httpx.create_ssl_context
    calls = []
    loop_thread = threading.get_ident()

    def build(**kwargs):
        calls.append(threading.get_ident())
        return boot(**kwargs)

    monkeypatch.setattr(transport, "_TLS", None, raising=False)
    monkeypatch.setattr(httpx, "create_ssl_context", build)
    client = Mock(side_effect=TimeoutError("client init"))
    monkeypatch.setattr(httpx, "AsyncClient", client)
    replies = await asyncio.gather(
        *(transport.fetch_bounded_json("https://unused.invalid") for _ in range(5))
    )
    assert len(calls) == 1 and loop_thread not in calls
    assert client.call_count == 5
    for call, response in zip(client.call_args_list, replies, strict=True):
        assert response.timeout_stage == "transport_setup"
        assert (
            call.kwargs["trust_env"] is False
            and call.kwargs["follow_redirects"] is False
        )
        assert call.kwargs["verify"].verify_mode == ssl.CERT_REQUIRED
        assert call.kwargs["verify"].check_hostname


def test_out_of_range_utc_conversion_is_invalid():
    now = datetime.now(UTC)
    for stamp in ("0001-01-01T00:01:00+05:00", "9999-12-31T23:59:59-08:00"):
        assert transport.parse_source_timestamp(stamp, collected_at=now) == (
            None,
            "INVALID_TIMESTAMP",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_s": float("nan")},
        {"timeout_s": float("inf")},
        {"timeout_s": 10**400},
        {"timeout_s": True},
        {"max_bytes": False},
        {"max_bytes": 0},
        {"max_bytes": transport.MAX_HTTP_BYTES + 1},
    ],
)
async def test_invalid_limits_rejected_before_transport(monkeypatch, kwargs):
    client = Mock()
    monkeypatch.setattr(httpx, "AsyncClient", client)
    with pytest.raises(ValueError):
        await transport.fetch_bounded_json("https://unused.invalid", **kwargs)
    client.assert_not_called()


@pytest.mark.asyncio
async def test_local_ca_failure_does_not_connect_or_assign_blame(monkeypatch):
    monkeypatch.setattr(transport, "_TLS", None)
    monkeypatch.setattr(
        httpx, "create_ssl_context", Mock(side_effect=OSError("private"))
    )
    client = Mock()
    monkeypatch.setattr(httpx, "AsyncClient", client)
    result = await collectors.collect_http_health("test", "https://unused.invalid")
    assert result.availability == "UNAVAILABLE"
    assert result.payload["reason"] == "COLLECTOR_SETUP"
    assert "private" not in repr(result)
    client.assert_not_called()
