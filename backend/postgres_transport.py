"""Explicit private-CA PostgreSQL transport for native TITAN staging."""

import os
import re
import ssl
from ipaddress import ip_address
from pathlib import Path

from sqlalchemy.engine import URL

_TLS_MODE = "OPSBLAZE_TITAN_POSTGRES_TLS"
_CA_FILE = "OPSBLAZE_TITAN_POSTGRES_CA_FILE"
_DNS_HOST = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?")


def _valid_host(host: str | None) -> bool:
    if not host or "%" in host:
        return False
    try:
        ip_address(host)
    except ValueError:
        return len(host) <= 253 and bool(_DNS_HOST.fullmatch(host))
    return True


def postgres_tls_options(url: URL) -> dict[str, ssl.SSLContext]:
    """When opted in, only an authenticated TCP connection is acceptable."""
    mode, ca_file = os.getenv(_TLS_MODE), os.getenv(_CA_FILE)
    if mode is None and ca_file is None:
        return {}
    if mode != "verify-full":
        raise ValueError("TITAN PostgreSQL TLS mode must be verify-full")
    if (url.drivername != "postgresql+asyncpg" or url.query or not _valid_host(url.host)
            or url.port is None or not 1 <= url.port <= 65535 or not url.username or not url.database):
        raise ValueError("TITAN PostgreSQL TLS requires one explicit asyncpg TCP endpoint with no URL query")
    if not ca_file or not Path(ca_file).is_absolute():
        raise ValueError("TITAN PostgreSQL TLS requires an absolute private CA file")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.hostname_checks_common_name = False
    try:
        context.load_verify_locations(cafile=ca_file)
    except (OSError, ValueError):
        raise ValueError("TITAN PostgreSQL TLS could not load the private CA file") from None
    if context.cert_store_stats()["x509_ca"] < 1:
        raise ValueError("TITAN PostgreSQL TLS requires at least one trusted CA")
    return {"ssl": context}
