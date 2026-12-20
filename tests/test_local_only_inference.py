"""TITAN package mode cannot use legacy advisory, even with an injected client."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend import alert_triage
from backend.investigator.advisory import advise_after_unhealthy
from backend.investigator.advisory_protocol import STRUCTURED_V1, request_advice
from backend.settings import Settings, get_settings


@pytest.fixture
def local_only(monkeypatch):
    monkeypatch.setenv("OPSBLAZE_INFERENCE_MODE", "local_only")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-token")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_local_only_rejects_enabled_legacy_advisory(local_only):
    with pytest.raises(ValueError, match="incompatible with local-only inference"):
        Settings(_env_file=None, ai_advisory_enabled=True)


@pytest.mark.asyncio
async def test_monitoring_run_refuses_before_building_provider_client(local_only, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("external client must not be constructed")

    monkeypatch.setattr(alert_triage.httpx, "AsyncClient", unexpected)
    with pytest.raises(ValueError, match="external inference is disabled"):
        await alert_triage.run({}, "fixture-model", "fixture-token")


@pytest.mark.asyncio
async def test_both_provider_transports_refuse_injected_clients(local_only):
    def unexpected(*args, **kwargs):
        pytest.fail("external client must not receive a request")

    with pytest.raises(ValueError, match="external inference is disabled"):
        await alert_triage.provider_request(SimpleNamespace(stream=unexpected), {})
    with pytest.raises(ValueError, match="external inference is disabled"):
        await request_advice(SimpleNamespace(responses=SimpleNamespace(create=unexpected)), "fixture-model", STRUCTURED_V1)


@pytest.mark.asyncio
@pytest.mark.parametrize("cache_only", [False, True])
async def test_pinned_and_cached_advisory_paths_leave_no_db_or_provider_effect(local_only, cache_only):
    def unexpected():
        pytest.fail("local-only mode must not open an advisory session")

    result = await advise_after_unhealthy(
        unexpected, "tenant", uuid4(), client=object(), model_id="previous-model", cache_only=cache_only)
    assert result is None


def test_titan_entrypoint_refuses_community_mode(monkeypatch):
    from backend.titan_api import create_app

    monkeypatch.setenv("OPSBLAZE_INFERENCE_MODE", "community")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValueError, match="TITAN requires"):
            create_app()
    finally:
        get_settings.cache_clear()
