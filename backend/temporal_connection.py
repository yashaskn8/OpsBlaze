"""Temporal TLS material is reloaded on every new connection."""

import os
import re
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from temporalio.client import Client
from temporalio.service import TLSConfig

from backend.settings import Settings


def validate_temporal_transport(settings: Settings) -> None:
    if settings.environment == "production" and not settings.temporal_tls_enabled:
        raise ValueError("production Temporal connection requires TLS")
    if settings.temporal_api_key and not settings.temporal_tls_enabled:
        raise ValueError("Temporal API keys require TLS")
    cert, key = settings.temporal_client_cert_file, settings.temporal_client_key_file
    name = settings.temporal_server_name
    if bool(cert) != bool(key) or (settings.temporal_mtls_required and not cert):
        raise ValueError("Temporal mTLS requires a certificate and private key")
    if name is not None and (len(name) > 253 or any(
        not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in name.split(".")
    )):
        raise ValueError("invalid Temporal server name")
    if cert or settings.temporal_ca_file or name:
        if not settings.temporal_tls_enabled:
            raise ValueError("Temporal transport material requires TLS")
        if not settings.temporal_ca_file or not name:
            raise ValueError("explicit Temporal transport requires CA and server name")


def _read(path: Path, *, secret=False) -> bytes:
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("expected absolute regular certificate paths")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and info.st_mode & (0o077 if secret else 0o022)):
                raise ValueError("unsafe Temporal transport file permissions")
            data = stream.read(131073)
    except OSError:
        raise ValueError("unreadable Temporal transport file") from None
    if not 0 < len(data) <= 131072:
        raise ValueError("invalid Temporal transport file size")
    return data


def transport(settings: Settings) -> TLSConfig | bool:
    validate_temporal_transport(settings)
    if not settings.temporal_ca_file:
        return settings.temporal_tls_enabled
    ca = _read(settings.temporal_ca_file)
    cert = key = None
    now = datetime.now(UTC)
    roots = x509.load_pem_x509_certificates(ca)
    if not roots or any(not root.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                        or not root.not_valid_before_utc <= now < root.not_valid_after_utc for root in roots):
        raise ValueError("invalid Temporal CA bundle")
    if settings.temporal_client_cert_file:
        cert = _read(settings.temporal_client_cert_file)
        key = _read(settings.temporal_client_key_file, secret=True)
        chain = x509.load_pem_x509_certificates(cert)
        if not chain or any(not c.not_valid_before_utc <= now < c.not_valid_after_utc for c in chain):
            raise ValueError("Temporal client certificate outside validity interval")
        if chain[0].public_key() != load_pem_private_key(key, password=None).public_key():
            raise ValueError("Temporal client key mismatch")
    return TLSConfig(server_root_ca_cert=ca, domain=settings.temporal_server_name,
                     client_cert=cert, client_private_key=key)


async def connect_temporal(settings: Settings, *, connect_timeout: timedelta | None = None) -> Client:
    tls = transport(settings)
    if settings.environment == "production" and not (settings.temporal_api_key or settings.temporal_client_cert_file):
        raise ValueError("production Temporal requires client authentication")
    return await Client.connect(
        settings.temporal_address, namespace=settings.temporal_namespace, tls=tls,
        api_key=settings.temporal_api_key or None,
        connect_timeout=connect_timeout or timedelta(seconds=10),
    )
