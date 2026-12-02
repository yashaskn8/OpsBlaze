"""Exercise pinned advisory routing through registered activities and Temporal."""

import asyncio
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from backend.api import app
from backend.database import get_engine, get_session, get_session_maker
from backend.investigator import advisory
from backend.models import (
    DecisionAssessment,
    Incident,
    IncidentPlan,
    ModelAdvisory,
    RouteDecision,
    SimulatorTarget,
)
from backend.routing import decision
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings, get_settings
from backend.workflows import activities
from backend.workflows.incident import IncidentWorkflow


class CountingProvider:
    def __init__(self, monkeypatch):
        self.models = []
        self.responses = self
        self.tool_requests = []
        self.tool_name = "abstain"
        self.client_options = []

        def create_client(**options):
            self.client_options.append(options)
            return self

        monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(AsyncOpenAI=create_client))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def create(self, *, model, **request):
        self.models.append(model)
        self.tool_requests.append(request)
        return SimpleNamespace(
            status="completed", usage=SimpleNamespace(total_tokens=37),
            output=[SimpleNamespace(type="function_call", name=self.tool_name,
                                    arguments="{}", status="completed")],
        )

    async def parse(self, *, model, **request):
        self.models.append(model)
        assert request["max_output_tokens"] == 128 and request["store"] is False
        return SimpleNamespace(
            status="completed",
            output_parsed={"next_probe": "ABSTAIN", "reason_code": "INSUFFICIENT_EVIDENCE"},
            usage=SimpleNamespace(total_tokens=37),
        )


async def seed(sessions, tenant, target="checkout"):
    async with sessions.begin() as session:
        session.add(SimulatorTarget(tenant_id=tenant, target_id=target, version=1, healthy=False, last_fence=0))
    async with sessions() as session:
        return await admit_incident(session, tenant, uuid4().hex, IncidentCreate(target_id=target))


@pytest.mark.parametrize("protocol", ["legacy", "unknown"])
async def test_deployed_advisory_route_uses_recorded_contract(sessions_fixture, monkeypatch, protocol):
    configure_advisory(monkeypatch, Settings(ai_advisory_enabled=True, ai_advisory_model="fixture"))
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    provider = CountingProvider(monkeypatch)
    incident = await seed(sessions_fixture, "tenant")
    route = await decision.select_route(sessions_fixture, "tenant", incident.id)
    async with sessions_fixture.begin() as session:
        row = await session.get(RouteDecision, route.id)
        features = dict(row.context_features)
        if protocol == "legacy":
            del features["advisory_protocol"]
        else:
            features["advisory_protocol"] = "future-unsupported-contract"
        row.context_features = features
    assert await activities.inspect_incident_read_only("tenant", str(incident.id)) == "ABSTAINED"
    assert provider.models == (["fixture"] if protocol == "legacy" else [])
    assert provider.tool_requests == []


async def test_version_result_after_investigation_deadline_cannot_propose(sessions_fixture, monkeypatch):
    from backend.investigator import baseline

    now = 0
    invoke = baseline.invoke_probe

    async def timed_probe(*args):
        nonlocal now
        result = await invoke(*args)
        if args[-1] == "simulator.version":
            now += 10
        return result

    monkeypatch.setattr(baseline, "time", SimpleNamespace(perf_counter=lambda: now))
    monkeypatch.setattr(baseline, "invoke_probe", timed_probe)
    incident = await seed(sessions_fixture, "slow")
    assert await baseline.inspect(sessions_fixture, "slow", incident.id, max_elapsed_seconds=5) == "ABSTAINED"
    async with sessions_fixture() as session:
        assert await session.scalar(select(IncidentPlan)) is None
        assessment = await session.scalar(select(DecisionAssessment))
        assert assessment.reason == "TOOL_UNAVAILABLE"


async def test_stalled_version_probe_is_cancelled_at_the_investigation_deadline(sessions_fixture, monkeypatch):
    from backend.investigator import baseline

    started = asyncio.Event()
    cancelled = asyncio.Event()
    invoke = baseline.invoke_probe

    async def stalled_probe(*args):
        if args[-1] == "simulator.version":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return await invoke(*args)

    monkeypatch.setattr(baseline, "invoke_probe", stalled_probe)
    incident = await seed(sessions_fixture, "deadline")
    result = await asyncio.wait_for(baseline.inspect(
        sessions_fixture, "deadline", incident.id, max_elapsed_seconds=0.5,
    ), timeout=2)
    assert started.is_set() and cancelled.is_set()
    assert result == "ABSTAINED"
    async with sessions_fixture() as session:
        assert await session.scalar(select(IncidentPlan)) is None
        assert (await session.scalar(select(DecisionAssessment))).reason == "TOOL_UNAVAILABLE"


async def test_stalled_advisory_settles_timeout_under_the_investigation_deadline(sessions_fixture, monkeypatch):
    from backend.investigator import baseline

    configure_advisory(monkeypatch, Settings(ai_advisory_enabled=True))
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def stalled_request(**_):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    provider = SimpleNamespace(responses=SimpleNamespace(create=stalled_request))
    incident = await seed(sessions_fixture, "advisory-deadline")
    result = await asyncio.wait_for(baseline.inspect(
        sessions_fixture, "advisory-deadline", incident.id, advisory_model="fixture",
        advisory_revision=advisory.TOOLS_V2, advisory_client=provider, max_elapsed_seconds=0.5,
    ), timeout=2)
    assert started.is_set() and cancelled.is_set() and result == "ABSTAINED"
    async with sessions_fixture() as session:
        row = await session.get(ModelAdvisory, incident.id)
        assert row.reason_code == "PROVIDER_TIMEOUT"
        assert row.response_metadata["reported_total_tokens"] is None
        assert await session.scalar(select(IncidentPlan)) is None


async def test_advisory_client_uses_only_the_declared_provider_destination(sessions_fixture, monkeypatch):
    from backend.investigator import baseline

    configure_advisory(monkeypatch, Settings(ai_advisory_enabled=True))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://undeclared.invalid/v1")
    provider = CountingProvider(monkeypatch)
    incident = await seed(sessions_fixture, "destination")
    assert await baseline.inspect(
        sessions_fixture, "destination", incident.id, advisory_model="fixture", advisory_revision=advisory.TOOLS_V2,
    ) == "ABSTAINED"
    options, = provider.client_options
    assert options["base_url"] == "https://api.openai.com/v1"
    assert options["max_retries"] == 0
    transport = options["http_client"]
    assert transport.follow_redirects is False and transport.trust_env is False
    assert transport.is_closed


def configure_advisory(monkeypatch, settings):
    monkeypatch.setattr(decision, "get_settings", lambda: settings)
    monkeypatch.setattr(advisory, "get_settings", lambda: settings)


@pytest.mark.parametrize(("tool", "outcome"), [
    ("abstain", "ABSTAINED"), ("request_version", "SIMULATOR_REVIEW_REQUIRED"),
    ("unexpected", "SIMULATOR_REVIEW_REQUIRED"),
])
async def test_pinned_tool_advice_through_activity(sessions_fixture, monkeypatch, tool, outcome):
    from backend.models import ContextManifest, ModelTokenWindow, ProbeCall

    configure_advisory(monkeypatch, Settings(ai_advisory_enabled=True, ai_advisory_model="fixture"))
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    provider = CountingProvider(monkeypatch)
    provider.tool_name = tool
    tenant = "private-tenant"
    incident = await seed(sessions_fixture, tenant, "private-target")
    route = await decision.select_route(sessions_fixture, tenant, incident.id)
    assert route.context_features["advisory_protocol"] == "advisory-tools-v2"
    assert await activities.inspect_incident_read_only(tenant, str(incident.id)) == outcome
    assert await activities.inspect_incident_read_only(tenant, str(incident.id)) == outcome
    assert provider.models == ["fixture"]
    request, = provider.tool_requests
    assert request["tool_choice"] == "required" and request["parallel_tool_calls"] is False
    assert request["store"] is False and request["max_output_tokens"] == 128
    assert {item["name"] for item in request["tools"]} == {"abstain", "request_version"}
    for item in request["tools"]:
        assert item["strict"] is True
        assert item["parameters"] == {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    for private in (tenant, incident.target_id, str(incident.id)):
        assert private not in str(request)
    async with sessions_fixture() as session:
        stored = await session.get(ModelAdvisory, incident.id)
        assert stored.tokens_used == 37 and stored.tokens_reserved == 512
        assert stored.state == ("FAILED" if tool == "unexpected" else "COMPLETE")
        window = await session.get(ModelTokenWindow, (tenant, stored.budget_window_start))
        assert window.used_tokens == 37
        manifest = await session.scalar(select(ContextManifest).where(
            ContextManifest.incident_id == incident.id, ContextManifest.step_no == 1,
        ))
        if tool != "unexpected":
            assert manifest.prompt_revision == "advisory-tools-v2"
        calls = (await session.scalars(select(ProbeCall.catalog_id).where(
            ProbeCall.incident_id == incident.id,
        ).order_by(ProbeCall.step_no))).all()
        assert calls == (["simulator.health"] if tool == "abstain" else ["simulator.health", "simulator.version"])


async def test_runbook_cannot_gain_model_use_and_disabled_pin_cannot_retry(
    sessions_fixture, monkeypatch,
):
    settings = Settings(ai_advisory_enabled=False, ai_advisory_model="local-synthetic")
    configure_advisory(monkeypatch, settings)
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    provider = CountingProvider(monkeypatch)
    runbook = await seed(sessions_fixture, "runbook")
    assert await activities.select_incident_route("runbook", str(runbook.id)) == "RUNBOOK"

    settings.ai_advisory_enabled = True
    assert await activities.inspect_incident_read_only("runbook", str(runbook.id)) == "SIMULATOR_REVIEW_REQUIRED"
    pin = await seed(sessions_fixture, "agent")
    assert await activities.select_incident_route("agent", str(pin.id)) == "AGENT_NO_MEMORY"
    settings.ai_advisory_enabled = False
    assert await activities.inspect_incident_read_only("agent", str(pin.id)) == "SIMULATOR_REVIEW_REQUIRED"
    settings.ai_advisory_enabled = True
    assert await activities.inspect_incident_read_only("agent", str(pin.id)) == "SIMULATOR_REVIEW_REQUIRED"
    assert provider.models == []
    async with sessions_fixture() as session:
        assert await session.get(ModelAdvisory, runbook.id) is None
        skipped = await session.get(ModelAdvisory, pin.id)
        assert (skipped.state, skipped.reason_code, skipped.tokens_reserved) == ("SKIPPED", "DISABLED", 0)


async def test_route_digest_changes_with_budget_and_production_never_pins_model(
    sessions_fixture, monkeypatch,
):
    settings = Settings(environment="production", ai_advisory_enabled=True, max_probe_calls_per_incident=3)
    configure_advisory(monkeypatch, settings)
    first = await seed(sessions_fixture, "tenant")
    async with sessions_fixture() as session:
        second = await admit_incident(session, "tenant", "second", IncidentCreate(target_id="checkout"))
    a = await decision.select_route(sessions_fixture, "tenant", first.id)
    settings.max_probe_calls_per_incident = 1
    b = await decision.select_route(sessions_fixture, "tenant", second.id)
    assert (a.route, a.model_id, a.model_token_reservation) == ("RUNBOOK", None, 0)
    assert b.route == "HANDOFF"
    assert a.context_digest != b.context_digest
    assert (await decision.select_route(sessions_fixture, "tenant", first.id)).context_digest == a.context_digest


async def test_unversioned_runbook_only_reuses_completed_legacy_advice(sessions_fixture, monkeypatch):
    settings = Settings(ai_advisory_enabled=False)
    configure_advisory(monkeypatch, settings)
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    provider = CountingProvider(monkeypatch)
    incident = await seed(sessions_fixture, "legacy")
    route = await decision.select_route(sessions_fixture, "legacy", incident.id)
    async with sessions_fixture.begin() as session:
        legacy = await session.get(RouteDecision, route.id)
        legacy.router_version = legacy.model_token_reservation = None
        session.add(ModelAdvisory(
            incident_id=incident.id, tenant_id="legacy", model_id="legacy-model", state="COMPLETE",
            next_probe="ABSTAIN", reason_code="INSUFFICIENT_EVIDENCE", tokens_reserved=512, tokens_used=11,
        ))
    settings.ai_advisory_enabled = True
    assert await activities.inspect_incident_read_only("legacy", str(incident.id)) == "ABSTAINED"
    assert provider.models == []


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_native_advisory_workflow_pins_model_before_use_and_replays(monkeypatch):
    settings = get_settings().model_copy(update={
        "ai_advisory_enabled": True, "ai_advisory_model": "original-test-model", "environment": "development",
    })
    configure_advisory(monkeypatch, settings)
    provider = CountingProvider(monkeypatch)
    sessions = get_session_maker()
    tenant = f"pinned-route-{uuid4().hex}"
    incident = await seed(sessions, tenant)
    try:
        route = await decision.select_route(sessions, tenant, incident.id)
        assert route.route == "AGENT_NO_MEMORY"
        assert not provider.models
        settings.ai_advisory_model = "ambient-replacement"
        async with await WorkflowEnvironment.start_local() as env:
            queue = f"advisory-{uuid4().hex}"
            async with Worker(
                env.client, task_queue=queue, workflows=[IncidentWorkflow],
                activities=[
                    activities.project_incident_status, activities.select_incident_route,
                    activities.inspect_incident_read_only, activities.apply_approved_simulator_plan,
                ],
            ):
                handle = await env.client.start_workflow(
                    IncidentWorkflow.run, args=[tenant, str(incident.id)], id=queue, task_queue=queue,
                )
                assert await asyncio.wait_for(handle.result(), 30) == "NEEDS_REVIEW"
                history = await handle.fetch_history()
        await Replayer(workflows=[IncidentWorkflow]).replay_workflow(history)
        assert await activities.inspect_incident_read_only(tenant, str(incident.id)) == "ABSTAINED"
        assert provider.models == ["original-test-model"]
        async with sessions() as session:
            assert (await session.get(Incident, incident.id)).status_projection == "NEEDS_REVIEW"
            stored = await session.get(RouteDecision, route.id)
            assert (stored.model_id, stored.model_token_reservation) == ("original-test-model", 512)
            advice = await session.get(ModelAdvisory, incident.id)
            assert (advice.state, advice.tokens_used) == ("COMPLETE", 37)
            assessment = await session.scalar(select(DecisionAssessment).where(
                DecisionAssessment.incident_id == incident.id,
            ))
            assert (assessment.outcome, assessment.reason) == ("ABSTAINED", "MODEL_UNCERTAINTY")
            assert await session.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == incident.id)) is None

        async def session_override():
            async with sessions() as session:
                yield session
        monkeypatch.setitem(app.dependency_overrides, get_session, session_override)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": settings.local_token}
            path = f"/v1/incidents/{incident.id}/route"
            response = await client.get(path, headers=headers)
            assert response.status_code == 200
            assert response.json()["model_id"] == "original-test-model"
            assert response.json()["router_version"] == decision.ROUTER_VERSION
            assert (await client.get(path, headers={**headers, "X-Tenant-Id": "other"})).status_code == 404
    finally:
        await get_engine().dispose()
