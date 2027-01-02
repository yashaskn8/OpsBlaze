"""A bounded history view distinguishes durable timestamps from present-day freshness."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api import app
from backend.database import get_session
from backend.models import Evidence, HypothesisStep
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings, get_settings


@pytest.mark.parametrize("has_history", [False, True])
async def test_workbench_exposes_only_recorded_view_provenance(sessions_fixture, monkeypatch, has_history):
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "history", "provenance", IncidentCreate(target_id="checkout"))

    observed = datetime(2025, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)
    captured = observed + timedelta(seconds=4)
    recorded = captured + timedelta(minutes=1)
    expiry = recorded + timedelta(days=1)
    ids = [uuid4(), uuid4(), uuid4()]
    if has_history:
        async with sessions_fixture.begin() as session:
            for index, evidence_id in enumerate(ids):
                excerpt = f"recorded sample {index}"
                session.add(Evidence(
                    id=evidence_id, tenant_id="history", incident_id=incident.id, target_id="checkout",
                    source="simulator.health", source_version="simulator-v1", validity="VALID",
                    classification="INTERNAL", sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
                    redacted_excerpt=excerpt, observed_at=observed, captured_at=captured,
                    expires_at=expiry if index == 0 else None,
                ))
            # The first record is cited twice; the third is stored but never cited.
            for step_no, refs in enumerate(([ids[0]], ids[:2]), start=1):
                session.add(HypothesisStep(
                    id=uuid4(), incident_id=incident.id, step_no=step_no, model_id="deterministic",
                    prompt_version="none", decision="ABSTAINED", probe_id="simulator.health",
                    cause_scores={}, evidence_ids=[str(ref) for ref in refs], created_at=recorded,
                ))

    settings = Settings(local_token="disposable-history-test")
    async def get_test_session():
        async with sessions_fixture() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, get_test_session)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    headers = {"X-Tenant-Id": "history", "X-OpsBlaze-Token": settings.local_token}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/v1/incidents/{incident.id}/investigation", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["evidence_view"] == {
        "scope": "DISPLAYED_CITED_ROWS_ONLY", "unique_records": 2 if has_history else 0,
        "freshness_basis": "AT_READ_TIME", "historical_admission_counts": None,
    }
    if not has_history:
        assert data["steps"] == []
        return
    assert [s["recorded_at"] for s in data["steps"]] == [recorded.isoformat()] * 2
    first, second = data["steps"][1]["evidence"]
    assert data["steps"][0]["evidence"] == [first]
    assert [first["id"], second["id"]] == [str(ident) for ident in ids[:2]]
    assert first["observed_at"] == second["observed_at"] == observed.isoformat()
    assert first["captured_at"] == second["captured_at"] == captured.isoformat()
    assert first["expires_at"] == expiry.isoformat() and second["expires_at"] is None
    assert first["freshness"] == "EXPIRED" and second["freshness"] == "STALE"
