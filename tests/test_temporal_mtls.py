"""Exercise the real SDK over a disposable loopback mTLS terminator."""

import asyncio
import ssl
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from temporalio.testing import WorkflowEnvironment

from backend.settings import Settings
from backend.temporal_connection import connect_temporal, transport


def issue(path, name, issuer=None, *, expired=False):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    certificate = (x509.CertificateBuilder().subject_name(subject)
                   .issuer_name(issuer[0].subject if issuer else subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(days=2))
                   .not_valid_after(now + timedelta(days=-1 if expired else 1))
                   .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), True)
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
                   .sign(issuer[1] if issuer else key, hashes.SHA256()))
    (path / name).write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private = path / (name + ".key")
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    private.chmod(0o600)
    return certificate, key


@pytest.fixture
def material(tmp_path):
    root = issue(tmp_path, "root")
    issue(tmp_path, "server.test", root)
    issue(tmp_path, "worker", root)
    issue(tmp_path, "expired", root, expired=True)
    return Settings(temporal_tls_enabled=True, temporal_server_name="server.test",
                    temporal_mtls_required=True, temporal_ca_file=tmp_path / "root",
                    temporal_client_cert_file=tmp_path / "worker", temporal_client_key_file=tmp_path / "worker.key")


def test_reject_partial_changed_and_expired_identity(material, tmp_path):
    for change in ({"temporal_tls_enabled": False}, {"temporal_server_name": "*"},
                   {"temporal_client_key_file": None}, {"temporal_client_key_file": tmp_path/"server.test.key"},
                   {"temporal_client_cert_file": tmp_path/"expired", "temporal_client_key_file": tmp_path/"expired.key"}):
        with pytest.raises(ValueError):
            transport(material.model_copy(update=change))
    first = transport(material)
    root = issue(tmp_path, "root")
    issue(tmp_path, "worker", root)
    assert transport(material).client_cert != first.client_cert


@pytest.mark.integration
async def test_disposable_temporal_mtls(material, tmp_path):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "server.test", tmp_path / "server.test.key")
    context.load_verify_locations(tmp_path / "root")
    context.verify_mode = ssl.CERT_REQUIRED
    context.set_alpn_protocols(["h2"])
    peers = []

    async def copy(reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    async with await WorkflowEnvironment.start_local() as env:
        host, port = env.client.service_client.config.target_host.rsplit(":", 1)

        async def relay(reader, writer):
            peers.append(writer.get_extra_info("peercert")["subjectAltName"])
            source, dest = await asyncio.open_connection(host, int(port))
            clients.callback(writer.transport.abort)
            clients.callback(dest.transport.abort)
            await asyncio.gather(copy(reader, dest), copy(source, writer), return_exceptions=True)

        async with await asyncio.start_server(relay, "127.0.0.1", 0, ssl=context) as server, AsyncExitStack() as clients:
            settings = material.model_copy(update={"temporal_address": f"127.0.0.1:{server.sockets[0].getsockname()[1]}"})
            client = await asyncio.wait_for(connect_temporal(settings), 8)
            assert await asyncio.wait_for(client.service_client.check_health(), 5)
            assert peers and all(("DNS", "worker") in peer for peer in peers)
            issue(tmp_path, "other")
            for change in ({"temporal_server_name": "other.test"}, {"temporal_ca_file": tmp_path/"other"},
                           {"temporal_client_cert_file": None, "temporal_client_key_file": None, "temporal_mtls_required": False}):
                with pytest.raises((RuntimeError, TimeoutError)):
                    async with asyncio.timeout(4):
                        bad = await connect_temporal(settings.model_copy(update=change), connect_timeout=timedelta(seconds=1))
                        await bad.service_client.check_health()
