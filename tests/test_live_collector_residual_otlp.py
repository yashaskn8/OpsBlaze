"""Additional owned collector output and lifecycle contracts; no external I/O."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import backend.live_collector as c


@pytest.mark.asyncio
async def test_otlp_stop_closes_existing_partial_body_connection_and_no_late_freshness():
    rx = c.LocalOTLPMetricsReceiver()
    port = await rx.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    body = json.dumps(
        {
            "resourceMetrics": [
                {"scopeMetrics": [{"metrics": [{"name": "late.metric"}]}]}
            ]
        }
    ).encode()
    try:
        writer.write(
            f"POST /v1/metrics HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            + body[:3]
        )
        await writer.drain()
        # Allow the real loopback handler to accept and begin the incomplete body.
        await asyncio.sleep(0.03)
        await asyncio.wait_for(rx.stop(), timeout=1.0)
        assert await asyncio.wait_for(reader.read(), timeout=0.5) == b""
        assert rx.received_batches == 0 and rx.last_received_at is None
    finally:
        writer.close()
        await writer.wait_closed()
        await rx.stop()


@pytest.mark.asyncio
async def test_otlp_repeated_start_reuses_same_live_listener():
    rx = c.LocalOTLPMetricsReceiver()
    try:
        first = await rx.start()
        second = await rx.start()
        assert first == second
    finally:
        await rx.stop()


@pytest.mark.asyncio
async def test_otlp_bounded_partial_connections_releases_capacity_and_restarts():
    rx = c.LocalOTLPMetricsReceiver()
    port = await rx.start()
    connections = []
    try:
        for _ in range(rx._MAX_CONNECTIONS):
            connections.append(await asyncio.open_connection("127.0.0.1", port))
        # All admitted sockets are genuinely pending a header. Leave one more
        # peer outside the admission bound; it must not consume another task.
        excess_reader, excess_writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            assert await asyncio.wait_for(excess_reader.read(), timeout=1.0) == b""
            assert len(rx._handlers) == rx._MAX_CONNECTIONS
        finally:
            excess_writer.close()
            await excess_writer.wait_closed()
        _, writer = connections.pop()
        writer.close()
        await writer.wait_closed()
        # A real peer disconnect produces EOF, releasing its occupied slot.
        for _ in range(100):
            if len(rx._handlers) < rx._MAX_CONNECTIONS:
                break
            await asyncio.sleep(0.01)
        assert len(rx._handlers) < rx._MAX_CONNECTIONS and rx.received_batches == 0
        _, replacement = await asyncio.open_connection("127.0.0.1", port)
        replacement.close()
        await replacement.wait_closed()
        await asyncio.wait_for(rx.stop(), timeout=1.0)
        assert not rx._handlers and not rx._writers and rx.received_batches == 0
        assert await rx.start() == port
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            result = await client.post(
                f"http://127.0.0.1:{port}/v1/metrics",
                json={
                    "resourceMetrics": [
                        {"scopeMetrics": [{"metrics": [{"name": "after.restart"}]}]}
                    ]
                },
            )
        assert (
            result.status_code == 200
            and rx.received_batches == 1
            and rx.metric_names == {"after.restart"}
        )
    finally:
        for _, writer in connections:
            writer.close()
        await asyncio.gather(
            *(writer.wait_closed() for _, writer in connections), return_exceptions=True
        )
        await rx.stop()


@pytest.mark.asyncio
async def test_otlp_metric_name_bound_and_malformed_scope_isolation():
    rx = c.LocalOTLPMetricsReceiver()
    port = await rx.start()
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            url = f"http://127.0.0.1:{port}/v1/metrics"
            invalid = {
                "resourceMetrics": [
                    {"scopeMetrics": [{"metrics": {"name": "not.an.array"}}]}
                ]
            }
            assert (await client.post(url, json=invalid)).status_code == 400
            assert rx.received_batches == 0 and not rx.metric_names
            payload = {
                "resourceMetrics": [
                    {
                        "scopeMetrics": [
                            {
                                "metrics": [
                                    {"name": f"fixture.metric.{i:05d}"}
                                    for i in range(8193)
                                ]
                            }
                        ]
                    }
                ]
            }
            assert (await client.post(url, json=payload)).status_code == 200
            assert rx.received_batches == 1 and len(rx.metric_names) == 8192
            assert (
                await client.post(
                    url,
                    json={
                        "resourceMetrics": [
                            {
                                "scopeMetrics": [
                                    {"metrics": [{"name": "another.valid.metric"}]}
                                ]
                            }
                        ]
                    },
                )
            ).status_code == 200
            assert (
                rx.received_batches == 2
                and len(rx.metric_names) == 8192
                and "another.valid.metric" not in rx.metric_names
            )
    finally:
        await rx.stop()
