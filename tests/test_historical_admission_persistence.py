"""Original native admission accounting survives ordinary database read-back."""
import time
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api import app
from backend.database import get_session
from backend.investigator.baseline import _write_step_tx
from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.historical_admission import build_historical_admission_receipt
from backend.models import Base, HypothesisStep, Incident
from backend.probes.read_only_collectors import collect_metrics_evidence
from backend.settings import Settings, get_settings


@pytest.mark.parametrize("input_kind", ["empty", "ordinary_local_computation"])
async def test_historical_admission_reopens_unchanged(tmp_path, monkeypatch, input_kind):
    # Disposable, inactive history fixture. Never dispatch or enroll a source.
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'history.sqlite3'}"
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    incident_id = uuid4()
    tenant = "history-contract"
    if input_kind == "ordinary_local_computation":
        durations = []
        for size in (600, 600, 600, 900, 900, 900):
            start = time.perf_counter_ns()
            result = sum(range(size))
            durations.append((time.perf_counter_ns() - start) / 1e6)
            assert result == size * (size - 1) // 2
        records = [collect_metrics_evidence(
            "controlled-local-computation", {"elapsed_ms": (durations[:3], durations[3:])},
            observed_at=datetime.now(UTC),
        )]
    else:
        records = []
    evaluated_at = datetime.now(UTC)
    report = analyze_operational_evidence(records, now=evaluated_at)
    original = report.evidence_summary["evidence_admission_ledger"]
    assert original["total_supplied_records"] == original["admitted_fresh_records"] == len(records)
    # The historical accounting does not grant a root cause or action.
    assert report.decision == "ABSTAIN"
    receipt = build_historical_admission_receipt(original, evaluated_at)
    assert receipt is not None
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as session:
            session.add(Incident(
                id=incident_id, tenant_id=tenant, client_key="history", request_sha256="0" * 64,
                target_id="checkout", status_projection="NEEDS_REVIEW",
            ))
            await session.flush()
            # Old/ordinary steps without a ledger remain SQL NULL.
            await _write_step_tx(session, incident_id, 1, [], "ABSTAINED", {},
                                 "none", tenant_id=tenant)
            await _write_step_tx(session, incident_id, 2, [], "ABSTAINED", {},
                                 "none", tenant_id=tenant, historical_evidence_admission=receipt)
        async with sessions.begin() as session:
            replay_at = datetime.now(UTC)
            replay_report = analyze_operational_evidence(records, now=replay_at)
            replay = build_historical_admission_receipt(
                replay_report.evidence_summary["evidence_admission_ledger"], replay_at,
            )
            # Same persisted step on retry remains the original receipt.
            await _write_step_tx(session, incident_id, 2, [], "ABSTAINED", {},
                                 "none", tenant_id=tenant, historical_evidence_admission=replay)
        async with sessions() as session:
            assert await session.scalar(text(
                "SELECT historical_evidence_admission IS NULL FROM hypothesis_step WHERE step_no=1"
            )) == 1
        await engine.dispose()

        engine = create_async_engine(database_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session:
            rows = (await session.scalars(
                select(HypothesisStep).where(HypothesisStep.incident_id == incident_id)
                .order_by(HypothesisStep.step_no)
            )).all()
        assert [item.historical_evidence_admission for item in rows] == [None, receipt]
        settings = Settings(local_token="disposable-history-persistence-test")
        async def session_override():
            async with sessions() as session:
                yield session
        monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
        monkeypatch.setitem(app.dependency_overrides, get_session, session_override)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/v1/incidents/{incident_id}/investigation", headers={
                "X-Tenant-Id": tenant, "X-OpsBlaze-Token": settings.local_token,
            })
        assert response.status_code == 200, response.text
        result = response.json()
        assert [s["historical_evidence_admission"] for s in result["steps"]] == [None, receipt]
        assert result["evidence_view"]["unique_records"] == 0
        assert result["evidence_view"]["historical_admission_counts"] is None
        assert [s["decision"] for s in result["steps"]] == ["ABSTAINED", "ABSTAINED"]
        assert result["recommendations"] == []
        assert result["latest_effect_state"] is None
    finally:
        await engine.dispose()
