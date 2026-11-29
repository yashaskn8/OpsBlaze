from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.models import ModelAdvisory
from backend.schemas import IncidentCreate
from backend.services import admit_incident


async def test_usage_report_preserves_zero_unknown_and_tenant_scope(sessions_fixture, monkeypatch):
    await verify_usage_report(sessions_fixture, monkeypatch)


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_native_usage_report_preserves_zero_unknown_and_tenant_scope(native_sessions_fixture, monkeypatch):
    await verify_usage_report(native_sessions_fixture, monkeypatch)


async def verify_usage_report(sessions, monkeypatch):
    from backend import advisory_usage

    tenant_a, tenant_b = uuid4().hex, uuid4().hex
    window = datetime(2026, 11, 1, 12, tzinfo=UTC)
    observations = (
        (tenant_a, window, 0, {"reported_total_tokens": 0}),
        (tenant_a, window, 525, {"reported_total_tokens": 525}),
        (tenant_a, window, 0, None),
        (tenant_a, window, 0, {"reported_total_tokens": None}),
        (tenant_b, window, 888, {"reported_total_tokens": 888}),
        (tenant_a, window + timedelta(minutes=1), 777, {"reported_total_tokens": 777}),
        (tenant_a, window + timedelta(minutes=2), 0, {"reported_total_tokens": True}),
    )
    for index, (tenant, minute, legacy_count, response) in enumerate(observations):
        async with sessions() as session:
            incident = await admit_incident(session, tenant, str(index), IncidentCreate(target_id="synthetic"))
        async with sessions.begin() as session:
            session.add(ModelAdvisory(
                incident_id=incident.id, tenant_id=tenant, model_id="fixture", state="FAILED",
                budget_window_start=minute, tokens_reserved=512, tokens_used=legacy_count,
                response_metadata=response,
            ))

    async with sessions() as session:
        report = await advisory_usage.reconcile_window(session, tenant_a, window)
        assert report["attempts"] == 4
        assert report["reported_tokens"] == 525
        assert report["unknown_usage"] == 2
        assert report["positive_variance_attempts"] == 1
        assert sorted(item["delta_tokens"] for item in report["observations"] if item["delta_tokens"] is not None) == [-512, 13]
        assert report["reserved_tokens"] == 2048
        assert report["known_token_variance"] == -499
        only_unknown = await advisory_usage.reconcile_window(session, tenant_a, window + timedelta(minutes=2))
        assert (only_unknown["unknown_usage"], only_unknown["reported_tokens"], only_unknown["known_token_variance"]) == (1, None, None)
        with pytest.raises(ValueError, match="aligned minute"):
            await advisory_usage.reconcile_window(session, tenant_a, window + timedelta(seconds=1))
        monkeypatch.setattr(advisory_usage, "MAX_OBSERVATIONS", 2)
        with pytest.raises(ValueError, match="sample limit"):
            await advisory_usage.reconcile_window(session, tenant_a, window)
