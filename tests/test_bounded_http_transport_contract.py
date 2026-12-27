"""Raw identity collection does not enable unsolicited decompression."""
import gzip
import json
from unittest.mock import Mock

import httpx
import pytest

from backend.probes.bounded_http import fetch_bounded_json
from test_defensive_runtime_hardening import _start_server


@pytest.mark.asyncio
async def test_unsolicited_compressed_content_is_rejected_before_decoding():
    payload = gzip.compress(json.dumps({"status": "ok"}).encode())
    def compressed_response(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Encoding", "gzip")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)
    server, port = _start_server({"/compressed": compressed_response})
    try:
        result = await fetch_bounded_json(f"http://127.0.0.1:{port}/compressed")
        assert result.error == "MALFORMED" and result.body is None
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_identity_transport_never_calls_the_decoded_byte_stream(monkeypatch):
    # The actual bounded HTTPX transport/loopback path still runs; only the
    # decoder entry point is prohibited to verify that raw collection is used.
    decode = Mock(side_effect=RuntimeError("decoded byte stream must not run"))
    monkeypatch.setattr(httpx.Response, "aiter_bytes", decode)
    server, port = _start_server({"/valid": (200, {"status":"ok"})})
    try:
        result = await fetch_bounded_json(f"http://127.0.0.1:{port}/valid")
        assert result.body == {"status":"ok"} and result.error is None
        decode.assert_not_called()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_transport_setup_timeout_has_bounded_stage_metadata(monkeypatch):
    client = Mock(side_effect=TimeoutError("local transport setup failed"))
    monkeypatch.setattr(httpx, "AsyncClient", client)
    result = await fetch_bounded_json("https://localhost:1/never-opened")
    assert result.error == "TIMEOUT" and result.timeout_stage == "transport_setup"
    assert result.status_code is None and result.body is None
    client.assert_called_once()
