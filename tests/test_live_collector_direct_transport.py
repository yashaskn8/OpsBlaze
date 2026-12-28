"""Disposable local transport boundary controls; no external proxy or service."""
import asyncio
import base64
import ipaddress
import json
import ssl
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from backend.live_collector import CollectorState, collect_airflow_api_observations


_PROXY_KEYS = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
               "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy")


def _clear_proxy(monkeypatch):
    for key in _PROXY_KEYS:
        monkeypatch.delenv(key, raising=False)


async def _http_server(response, *, context=None):
    requests = []
    async def handler(reader, writer):
        try:
            header = await reader.readuntil(b"\r\n\r\n")
            requests.append(header)
            code, body, headers = response(header)
            writer.write(
                b"HTTP/1.1 " + code + b"\r\nContent-Type: application/json\r\n"
                + b"Content-Length: " + str(len(body)).encode()
                + b"\r\nConnection: close\r\n" + headers + b"\r\n" + body
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
    server = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=context)
    return server, requests, server.sockets[0].getsockname()[1]


def _airflow(header):
    path = header.split(b"\r\n", 1)[0].split()[1]
    if path == b"/health":
        obj = {"metadatabase": {"status": "healthy"}, "scheduler": {"status": "healthy"}}
    elif path.startswith(b"/api/v1/pools"):
        obj = {"pools": []}
    else:
        obj = {"dag_runs": []}
    return b"200 OK", json.dumps(obj).encode(), b""


async def _collect(url, **kwargs):
    return await collect_airflow_api_observations(
        url, tenant="fixture-tenant", source="fixture-source", state=CollectorState(),
        max_retries=0, **kwargs,
    )


@pytest.mark.parametrize("scheme", ["http", "socks5"])
async def test_local_collector_does_not_mount_ambient_proxy(monkeypatch, scheme):
    _clear_proxy(monkeypatch)
    target, target_requests, port = await _http_server(_airflow)
    sink, proxy_requests, proxy_port = await _http_server(lambda _: (b"502 Bad Gateway", b"{}", b""))
    try:
        # Deliberately do not rely on NO_PROXY. Both target and proxy are disposable loopback sockets.
        for key in _PROXY_KEYS[:6]:
            monkeypatch.setenv(key, f"{scheme}://127.0.0.1:{proxy_port}")
        _, snapshot = await _collect(f"http://127.0.0.1:{port}")
        assert (snapshot["reachable"], bool(target_requests), bool(proxy_requests)) == (True, True, False)
    finally:
        target.close()
        sink.close()
        await target.wait_closed()
        await sink.wait_closed()


def _private_ca(tmp_path):
    now = datetime.now(UTC)
    root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OpsBlaze disposable CA")])
    ca = (x509.CertificateBuilder().subject_name(root_name).issuer_name(root_name)
          .public_key(root_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now-timedelta(hours=1)).not_valid_after(now+timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .sign(root_key, hashes.SHA256()))
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
            .issuer_name(root_name).public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(hours=1)).not_valid_after(now+timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(root_key, hashes.SHA256()))
    ca_path, cert_path, key_path = (tmp_path / name for name in ("ca.pem", "leaf.pem", "leaf-key.pem"))
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    key_path.chmod(0o600)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    return ca_path, context


async def test_local_collector_preserves_verified_private_ca_and_explicit_auth(monkeypatch, tmp_path):
    _clear_proxy(monkeypatch)
    ca, context = _private_ca(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    target, requests, port = await _http_server(_airflow, context=context)
    try:
        url = f"https://127.0.0.1:{port}"
        _, accepted = await _collect(url, auth=("fixture-user", "fixture-pass"))
        assert accepted["reachable"] is True and requests
        expected = b"authorization: basic " + base64.b64encode(b"fixture-user:fixture-pass").lower()
        assert all(expected in header.lower() for header in requests)
        observed = len(requests)
        # A fresh connection with no trust anchor must fail before sending request credentials.
        monkeypatch.delenv("SSL_CERT_FILE")
        _, rejected = await _collect(url, auth=("fixture-user", "fixture-pass"))
        assert rejected["reachable"] is False and len(requests) == observed
    finally:
        target.close()
        await target.wait_closed()


async def test_local_collector_does_not_follow_redirect_to_other_target(monkeypatch):
    _clear_proxy(monkeypatch)
    sink, sink_requests, sink_port = await _http_server(_airflow)
    target, target_requests, port = await _http_server(
        lambda _: (b"302 Found", b"{}", f"Location: http://127.0.0.1:{sink_port}/health\r\n".encode()),
    )
    try:
        _, snapshot = await _collect(f"http://127.0.0.1:{port}", auth=("fixture-user", "fixture-pass"))
        assert snapshot["reachable"] is False and target_requests
        assert not sink_requests
    finally:
        target.close()
        sink.close()
        await target.wait_closed()
        await sink.wait_closed()
