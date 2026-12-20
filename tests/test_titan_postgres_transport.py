import ssl

import pytest
from sqlalchemy.engine import make_url

from backend import database, monitoring_database
from backend.postgres_transport import postgres_tls_options

DSN = "postgresql+asyncpg://fixture:dummy@db.example.test:5432/fixture"
MODE = "OPSBLAZE_TITAN_POSTGRES_TLS"
CA = "OPSBLAZE_TITAN_POSTGRES_CA_FILE"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.delenv(CA, raising=False)


@pytest.fixture
def private_ca(monkeypatch, tmp_path):
    ca = tmp_path / "fixture-ca.pem"
    loaded = []
    monkeypatch.setenv(MODE, "verify-full")
    monkeypatch.setenv(CA, str(ca))
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", lambda self, *, cafile: loaded.append(cafile))
    monkeypatch.setattr(ssl.SSLContext, "cert_store_stats", lambda self: {"x509_ca": 1})
    return ca, loaded


def test_default_does_not_change_community_transport():
    assert postgres_tls_options(make_url("sqlite+aiosqlite:///:memory:")) == {}
    assert postgres_tls_options(make_url(DSN)) == {}


@pytest.mark.parametrize("mode,ca", [
    (None, "/unused"), ("", None), ("require", "/unused"),
    ("verify-full", None), ("verify-full", "relative-ca.pem"),
])
def test_partial_or_weakened_configuration_is_not_silently_ignored(monkeypatch, mode, ca):
    if mode is not None:
        monkeypatch.setenv(MODE, mode)
    if ca is not None:
        monkeypatch.setenv(CA, ca)
    with pytest.raises(ValueError, match="TITAN PostgreSQL TLS"):
        postgres_tls_options(make_url(DSN))


@pytest.mark.parametrize("dsn", [
    "sqlite+aiosqlite:///:memory:",
    "postgresql+psycopg://fixture@db.example.test:5432/fixture",
    "postgresql+asyncpg://fixture@db.example.test/fixture",
    "postgresql+asyncpg://fixture@db.example.test:0/fixture",
    "postgresql+asyncpg://fixture@db.example.test:65536/fixture",
    "postgresql+asyncpg://fixture@:5432/fixture",
    "postgresql+asyncpg://db.example.test:5432/fixture",
    "postgresql+asyncpg://fixture@db.example.test:5432/",
    "postgresql+asyncpg://fixture@db.example.test,other.test:5432/fixture",
    DSN + "?host=other.example.test",
    DSN + "?ssl=disable",
])
def test_requires_one_explicit_tcp_authority(private_ca, dsn):
    with pytest.raises(ValueError, match="one explicit asyncpg TCP endpoint"):
        postgres_tls_options(make_url(dsn))
    assert private_ca[1] == []


@pytest.mark.parametrize("host", ["db.example.test", "127.0.0.1", "[fd42::1]"])
def test_custom_ca_hostname_and_protocol_policy(private_ca, host):
    ca, loaded = private_ca
    ssl_context = postgres_tls_options(make_url(DSN.replace("db.example.test", host)))["ssl"]
    assert loaded == [str(ca)]
    assert ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert ssl_context.check_hostname
    assert not ssl_context.hostname_checks_common_name
    assert ssl_context.minimum_version == ssl.TLSVersion.TLSv1_2


def test_missing_ca_does_not_fall_back_to_system_ca(monkeypatch, tmp_path):
    monkeypatch.setenv(MODE, "verify-full")
    monkeypatch.setenv(CA, str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="could not load"):
        postgres_tls_options(make_url(DSN))


def test_both_runtime_engines_use_the_same_strict_policy(private_ca, monkeypatch):
    monkeypatch.setenv("OPSBLAZE_MONITORING_DATABASE_URL", DSN)
    monkeypatch.setattr(database, "get_settings", lambda: type("Fixture", (), {"database_url": DSN})())
    monkeypatch.setattr(database, "create_async_engine", lambda url, **opts: opts)
    monkeypatch.setattr(monitoring_database, "create_async_engine", lambda url, **opts: opts)
    api = database.get_engine.__wrapped__()["connect_args"]
    monitor = monitoring_database.monitoring_engine()["connect_args"]
    assert api["ssl"].check_hostname and monitor["ssl"].check_hostname
    assert monitor["server_settings"]["statement_timeout"] == "10000"
    assert api["timeout"] == monitor["timeout"] == 10
