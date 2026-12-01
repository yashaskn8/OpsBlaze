"""Native reader contract; run only in the disposable, restricted CI database."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.evaluation.shadow_window import ROUTER_VERSION, dedicated_url, read_window
from backend.models import Incident, RouteDecision
from backend.settings import get_settings

pytestmark = [pytest.mark.integration, pytest.mark.pg_e2e, pytest.mark.asyncio]


async def test_native_shadow_reader_scope_boundaries_and_overflow(native_sessions_fixture, monkeypatch):
    tenant = 'shadow-native-ci'
    other = 'shadow-native-other'
    cases = [(tenant, 3600, 1, ROUTER_VERSION), (tenant, 7199, 1, ROUTER_VERSION),
             (tenant, 7200, 1, ROUTER_VERSION), (tenant, 3599, 1, ROUTER_VERSION),
             (tenant, 4000, 2, ROUTER_VERSION), (tenant, 4000, 1, 'old-router'),
             (other, 4000, 1, ROUTER_VERSION)]
    async with native_sessions_fixture.begin() as session:
        for scope, at, decision, version in cases:
            incident = Incident(id=uuid4(), tenant_id=scope, client_key=uuid4().hex,
                                request_sha256='a' * 64, target_id='checkout')
            session.add(incident)
            await session.flush()
            session.add(RouteDecision(id=uuid4(), tenant_id=scope, incident_id=incident.id,
                                      decision_no=decision, policy_id='test', context_digest='b' * 64,
                                      risk_band='LOW', route='HANDOFF', selection_reason='test',
                                      propensity=100, cost_cap_probes=2, router_version=version,
                                      context_features={'probe_limit': at},
                                      created_at=datetime.fromtimestamp(at, timezone.utc)))

    records = await read_window(tenant, 2, 3600, 7200)
    assert records == [{'route': 'HANDOFF', 'context_features': {'probe_limit': at}} for at in (3600, 7199)]
    assert await read_window(other, 2, 3600, 7200) == []
    with pytest.raises(ValueError, match='exceeds configured limit'):
        await read_window(tenant, 1, 3600, 7200)

    engine = create_async_engine(dedicated_url(), hide_parameters=True)
    try:
        for statement in ('SELECT incident_id FROM public.route_decision',
                          "UPDATE public.route_decision SET route = 'HANDOFF'"):
            with pytest.raises(DBAPIError):
                async with engine.begin() as conn:
                    await conn.execute(text(statement))
    finally:
        await engine.dispose()

    monkeypatch.setenv('OPSBLAZE_SHADOW_DATABASE_URL', get_settings().database_url)
    with pytest.raises(ValueError, match='privileged'):
        await read_window(tenant, 2, 3600, 7200)
