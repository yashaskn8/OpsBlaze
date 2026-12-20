from types import SimpleNamespace

import pytest

from scripts import verify_titan_native as native


@pytest.fixture
def disposable(monkeypatch):
    def dsn(role):
        return f"postgresql+asyncpg://{role}:fixture@127.0.0.1:5432/opsblaze_titan_disposable"

    settings = SimpleNamespace(environment="development", inference_mode="local_only",
                               live_policy_promotion=False, effect_adapter="simulator",
                               ai_advisory_enabled=False, local_token="fixture",
                               database_url=dsn(native.OWNER))
    monkeypatch.setattr(native, "get_settings", lambda: settings)
    monkeypatch.setenv("TITAN_DISPOSABLE_NATIVE_E2E", "1")
    monkeypatch.setenv("OPSBLAZE_MONITORING_DATABASE_URL", dsn(native.INGESTOR))
    return settings


def test_disposable_native_qualification_preflight(disposable):
    assert native.require_disposable_configuration() is disposable


@pytest.mark.parametrize(("key", "value"), [
    ("environment", "production"), ("inference_mode", "community"),
    ("ai_advisory_enabled", True), ("live_policy_promotion", True), ("local_token", None),
    ("database_url", "postgresql+asyncpg://titan_native_owner@db.example:5432/opsblaze_titan_disposable"),
    ("database_url", "postgresql+asyncpg://titan_native_owner@127.0.0.1:5432/opsblaze"),
    ("database_url", "postgresql+asyncpg://titan_native_ingest@127.0.0.1:5432/opsblaze_titan_disposable"),
])
def test_production_external_or_wrong_role_is_refused(disposable, key, value):
    setattr(disposable, key, value)
    with pytest.raises(ValueError, match="qualification"):
        native.require_disposable_configuration()


def test_native_run_requires_opt_in_and_dedicated_integration_role(disposable, monkeypatch):
    monkeypatch.delenv("TITAN_DISPOSABLE_NATIVE_E2E")
    with pytest.raises(ValueError, match="qualification"):
        native.require_disposable_configuration()
    monkeypatch.setenv("TITAN_DISPOSABLE_NATIVE_E2E", "1")
    monkeypatch.setenv("OPSBLAZE_MONITORING_DATABASE_URL", disposable.database_url)
    with pytest.raises(ValueError, match="loopback database"):
        native.require_disposable_configuration()
