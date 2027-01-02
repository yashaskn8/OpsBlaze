"""The workbench receives bounded source details through an authenticated read."""

import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api import app
from backend.database import get_session
from backend.models import (
    DecisionAssessment,
    Evidence,
    HypothesisStep,
    Incident,
    ModelAdvisory,
    OutcomeRevision,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings, get_settings


async def test_investigation_refresh_bounds_history_and_redacts_foreign_refs(sessions_fixture, monkeypatch):
    async with sessions_fixture() as session:
        own = await admit_incident(session, "own", "workbench", IncidentCreate(target_id="checkout"))
        other = await admit_incident(session, "other", "workbench", IncidentCreate(target_id="checkout"))
    own_id, foreign_id = uuid4(), uuid4()
    async with sessions_fixture.begin() as session:
        for scope, incident, evidence_id, excerpt in (
            ("own", own, own_id, "allowed redacted excerpt"),
            ("other", other, foreign_id, "foreign-only excerpt"),
        ):
            session.add(Evidence(
                id=evidence_id, tenant_id=scope, incident_id=incident.id, target_id="checkout",
                source="simulator.health", source_version="simulator-v1", validity="VALID",
                classification="INTERNAL", sha256=hashlib.sha256(excerpt.encode()).hexdigest(), redacted_excerpt=excerpt,
                observed_at=datetime.now(UTC),
            ))
        session.add_all([
            HypothesisStep(
                id=uuid4(), incident_id=own.id, step_no=index, model_id="deterministic",
                prompt_version="none", decision="ABSTAINED", probe_id="simulator.health",
                cause_scores={"simulated_target_unhealthy": 1, "unapproved-label": 1},
                evidence_ids=[str(own_id), str(foreign_id), {"private": "unsupported raw value"}],
                competing_hypotheses=[
                    {"cause": "simulated_target_unhealthy", "status": "SUPPORTED",
                     "supporting_evidence_ids": [str(foreign_id), str(own_id), str(own_id)],
                     "counter_evidence_ids": []},
                    {"cause": "no_simulated_fault", "status": "REFUTED",
                     "supporting_evidence_ids": [], "counter_evidence_ids": [str(own_id)]},
                    {"cause": "transient_or_version_drift", "status": "CANDIDATE",
                     "supporting_evidence_ids": [str(uuid4())], "counter_evidence_ids": []},
                    {"cause": "unapproved-label", "status": "unsupported raw value"},
                ] if index == 21 else None,
            )
            for index in range(1, 22)
        ])
        session.add(DecisionAssessment(
            id=uuid4(), tenant_id="own", incident_id=own.id, step_no=21, feature_version="lab",
            threshold_version="lab", evidence_digest="0" * 64, risk_score=100,
            reason="TOOL_UNAVAILABLE", outcome="ABSTAINED",
        ))
        session.add(OutcomeRevision(
            id=uuid4(), tenant_id="own", incident_id=own.id, revision=1, label="FAILED",
            reason="internal human feedback", witness_source="SIMULATOR_WITNESS",
        ))
        session.add(ModelAdvisory(
            incident_id=own.id, tenant_id="own", state="FAILED", reason_code="PROVIDER_UNAVAILABLE",
            model_id="synthetic-provider-name", next_probe="untrusted provider text",
            tokens_used=0, tokens_reserved=512,
        ))

    settings = Settings(local_token="disposable-test", max_probe_calls_per_incident=3)
    async def session_override():
        async with sessions_fixture() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, session_override)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    headers = {"X-Tenant-Id": "own", "X-OpsBlaze-Token": settings.local_token}
    path = f"/v1/incidents/{own.id}/investigation"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 422
        assert (await client.get(path, headers={**headers, "X-OpsBlaze-Token": "bad-test-token"})).status_code == 401
        assert (await client.get(path, headers={**headers, "X-Tenant-Id": "other"})).status_code == 404
        response = await client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    assert str(foreign_id) not in response.text
    assert all(value not in response.text for value in (
        "foreign-only excerpt", "unsupported raw value", "internal human feedback", "unapproved-label",
        "synthetic-provider-name", "untrusted provider text",
    ))
    body = response.json()
    assert body["incident"]["id"] == str(own.id)
    assert body["probe_budget"] == {"used": 0, "limit": 3, "remaining": 3}
    assert body["steps_truncated"]
    assert [step["step_no"] for step in body["steps"]] == list(range(2, 22))
    last = body["steps"][-1]
    assert last["hypotheses"] == ["simulated_target_unhealthy"]
    assert body["steps"][0]["competing_hypotheses"] == []
    assert last["competing_hypotheses"] == [
        {"cause": "simulated_target_unhealthy", "status": "INSUFFICIENT_EVIDENCE",
         "supporting_evidence_ids": [str(own_id)], "counter_evidence_ids": []},
        {"cause": "no_simulated_fault", "status": "REFUTED",
         "supporting_evidence_ids": [], "counter_evidence_ids": [str(own_id)]},
        {"cause": "transient_or_version_drift", "status": "CANDIDATE",
         "supporting_evidence_ids": [], "counter_evidence_ids": []},
    ]
    assert last["incomplete_evidence"]
    assert [record["id"] for record in last["evidence"]] == [str(own_id)]
    assert body["latest_assessment"] == {"reason": "TOOL_UNAVAILABLE", "outcome": "ABSTAINED", "step_no": 21}
    assert body["advisory_fallback_reason"] == "PROVIDER_UNAVAILABLE"
    assert body["recovery"]["latest_outcome_label"] == "FAILED"
    assert body["recovery"]["latest_outcome_witness_source"] == "SIMULATOR_WITNESS"
    assert body["recovery"]["latest_outcome_id"] is not None
    assert body["recovery"]["latest_outcome_recorded_at"].endswith("+00:00")
    assert body["recovery"]["admission_to_recorded_witness_ms"] is None


@pytest.mark.parametrize("state,reason,scope,projected", [
    ("COMPLETE", "INSUFFICIENT_EVIDENCE", "own", None),
    ("RESERVED", None, "own", None),
    ("FAILED", "untrusted text", "own", "UNKNOWN"),
    ("FAILED", "UNCONFIRMED", "other", None),
    ("FAILED", "INVALID_RESPONSE", "own", "INVALID_RESPONSE"),
    ("FAILED", "BUDGET_EXCEEDED", "own", "BUDGET_EXCEEDED"),
    ("FAILED", "PROVIDER_TIMEOUT", "own", "PROVIDER_TIMEOUT"),
    ("SKIPPED", "CONTEXT_UNAVAILABLE", "own", "CONTEXT_UNAVAILABLE"),
    ("SKIPPED", "BUDGET_DENIED", "own", "BUDGET_DENIED"),
])
async def test_investigation_only_projects_scoped_typed_fallback(
    sessions_fixture, state, reason, scope, projected,
):
    from backend.workbench import read_investigation

    async with sessions_fixture() as session:
        incident = await admit_incident(session, "own", "fallback", IncidentCreate(target_id="checkout"))
    async with sessions_fixture.begin() as session:
        session.add(ModelAdvisory(
            incident_id=incident.id, tenant_id=scope, state=state, reason_code=reason,
            model_id="synthetic", tokens_used=0, tokens_reserved=0,
        ))
    async with sessions_fixture() as session:
        report = await read_investigation(session, "own", incident.id, 3)
    assert report["advisory_fallback_reason"] == projected


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_postgres_workbench_uses_one_snapshot_during_concurrent_update(monkeypatch):
    from backend import workbench

    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tenant = f"workbench-{uuid4().hex}"
    opened = asyncio.Event()
    changed = asyncio.Event()
    lookup = workbench.find_incident

    async def paused_lookup(*args):
        row = await lookup(*args)
        opened.set()
        await changed.wait()
        return row

    async def session_override():
        async with sessions() as session:
            yield session

    monkeypatch.setattr(workbench, "find_incident", paused_lookup)
    monkeypatch.setitem(app.dependency_overrides, get_session, session_override)
    try:
        async with sessions() as session:
            incident = await admit_incident(session, tenant, "snapshot", IncidentCreate(target_id="checkout"))
        headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": settings.local_token}
        path = f"/v1/incidents/{incident.id}/investigation"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                first = tasks.create_task(client.get(path, headers=headers))
                await opened.wait()
                async with sessions.begin() as session:
                    live = await session.get(Incident, incident.id)
                    live.probe_used = 1
                    session.add(OutcomeRevision(
                        id=uuid4(), tenant_id=tenant, incident_id=incident.id, revision=1, label="FAILED",
                        reason="synthetic observation", witness_source="SIMULATOR_WITNESS",
                    ))
                    session.add(ModelAdvisory(
                        incident_id=incident.id, tenant_id=tenant, state="FAILED",
                        model_id="synthetic", reason_code="PROVIDER_UNAVAILABLE",
                        tokens_used=0, tokens_reserved=512,
                    ))
                changed.set()
            before = first.result().json()
            after = (await client.get(path, headers=headers)).json()
        assert before["probe_budget"]["used"] == 0
        assert before["recovery"]["latest_outcome_label"] is None
        assert before["advisory_fallback_reason"] is None
        assert after["probe_budget"]["used"] == 1
        assert after["recovery"]["latest_outcome_label"] == "FAILED"
        assert after["advisory_fallback_reason"] == "PROVIDER_UNAVAILABLE"
    finally:
        await engine.dispose()
