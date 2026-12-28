"""Continuous shadow drift (PSI/JSD/TV/abstention), monitoring durability, and reconciler bounds."""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.adapters.simulator import SimulatorAdapter
from backend.evaluation.shadow_ml import digest, fit_artifact, shadow_batch
from backend.evaluation.shadow_route_audit import audit_records, trace_audit
from backend.models import MonitoringObservation, MonitoringRun, MonitoringSource
from backend.monitoring_database import monitoring_engine, verify_ingest_role
from backend.monitoring_history import STEP, WINDOW, history_result
from backend.monitoring_projection import snapshot_digest
from backend.monitoring_run_store import lookup_run, publish_run
from backend.settings import get_settings
from backend.workers.reconciler import (
    compare_temporal_projection,
    reconcile_unresolved_effects,
)


def _training_rows(n: int = 160):
    splits = ("train", "calibration", "validation", "test")
    rows = []
    for i in range(n):
        split = splits[i % 4]
        propose = (i // 4) % 2 == 0
        rows.append({
            "case_id": f"drift-case-{i}",
            "family": f"fam-{split}-{i % 12}",
            "split": split,
            "expected": "PROPOSE" if propose else "ABSTAIN",
            "features": {
                "target_available": True,
                "unresolved_effects_on_target": 0 if propose else 2,
                "disputed_outcomes_on_target": 0 if propose else 1,
                "probe_limit": 2 if propose else 1,
                "source_freshness": "FRESH" if propose else "STALE",
            },
        })
    return rows


def test_shadow_drift_psi_jsd_tv_and_abstention_under_shift():
    model, report = fit_artifact(_training_rows())
    assert report["promotion_eligible"] is False
    pin = digest(model)

    in_dist = [r["features"] for r in _training_rows(64)]
    clean = shadow_batch(model, pin, in_dist, psi_threshold=0.25, jsd_threshold=0.1)
    assert clean["promotion_eligible"] is False
    assert clean["drift_state"] == "NO_DRIFT_DETECTED"
    assert clean["max_total_variation"] >= 0.0
    assert clean["max_psi"] >= 0.0
    assert 0.0 <= clean["max_jsd"] <= 1.0
    assert 0.0 <= clean["abstention_rate"] <= 1.0

    # Shifted out-of-distribution feature batch triggers DRIFT and 100% abstention.
    shifted = [{
        "target_available": False,
        "unresolved_effects_on_target": 12,
        "disputed_outcomes_on_target": 5,
        "probe_limit": 0,
        "source_freshness": "EXPIRED",
    } for _ in range(40)]
    drifted = shadow_batch(model, pin, shifted, psi_threshold=0.25, jsd_threshold=0.1)
    assert drifted["promotion_eligible"] is False
    assert drifted["drift_state"] == "DRIFT"
    assert drifted["max_psi"] >= 0.25
    assert drifted["max_jsd"] >= 0.1
    assert drifted["abstention_rate"] == 1.0
    assert all(p["decision"] == "ABSTAIN" for p in drifted["predictions"])

    # Insufficient sample (< min_samples) must also abstain 100%.
    small = shadow_batch(model, pin, in_dist[:10], min_samples=30)
    assert small["drift_state"] == "INSUFFICIENT_SAMPLE"
    assert small["abstention_rate"] == 1.0

    # Tampered artifact fails digest verification before scoring.
    tampered = dict(model, intercept=model["intercept"] + 1.0)
    with pytest.raises(ValueError):
        shadow_batch(tampered, pin, in_dist)

    # Read-only route audit preserves non-promotion and trace bounds.
    route_rows = [{"route": "HANDOFF", "context_features": f} for f in shifted]
    audit = audit_records(model, pin, route_rows)
    assert audit["promotion_eligible"] is False
    assert audit["drift_state"] == "DRIFT"
    assert audit["shadow_proposals"] == 0
    trace_audit(audit)


@pytest.mark.integration
@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_pg_monitoring_run_idempotent_recovery_after_restart(native_sessions_fixture):
    from test_monitoring_projection import fixture

    engine1 = monitoring_engine()
    role = engine1.url.username
    sessions1 = async_sessionmaker(engine1, expire_on_commit=False)
    tenant = "monitor-rec-" + uuid4().hex[:12]
    source = "prom-rec-" + uuid4().hex[:12]
    request = {
        "run_id": str(uuid4()),
        "tenant": tenant,
        "source": source,
        "config_sha256": "b" * 64,
    }
    try:
        async with native_sessions_fixture.begin() as s:
            await s.execute(update(MonitoringSource).where(MonitoringSource.ingest_role == role).values(ingest_role=None))
            s.add(MonitoringSource(
                source_id=source,
                tenant_id=tenant,
                config_sha256=request["config_sha256"],
                enabled=True,
                ingest_role=role,
            ))
        await verify_ingest_role(engine1, request)
        obs, cycle = fixture()
        obs["observed_at"] = "2026-12-01T12:00:00Z"
        obs["service_evidence"]["config_sha256"] = request["config_sha256"]
        cycle["source_id"] = source
        cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(obs)
        async with sessions1() as s:
            first = await publish_run(s, request, obs, cycle)
    finally:
        await engine1.dispose()

    # Reconnect fresh engine/sessions simulating worker process restart against PG16.
    engine2 = monitoring_engine()
    sessions2 = async_sessionmaker(engine2, expire_on_commit=False)
    try:
        async with sessions2() as s:
            replayed = await publish_run(s, request, obs, cycle)
            assert replayed == first
            assert await lookup_run(s, request) == first
            runs = (await s.scalars(select(MonitoringRun).where(MonitoringRun.run_id == request["run_id"]))).all()
            observations = (await s.scalars(
                select(MonitoringObservation).where(MonitoringObservation.source_id == source)
            )).all()
            assert len(runs) == 1
            assert len(observations) == 1
    finally:
        await engine2.dispose()
        async with native_sessions_fixture.begin() as s:
            await s.execute(update(MonitoringSource).where(MonitoringSource.source_id == source).values(ingest_role=None))


@pytest.mark.asyncio
async def test_monitoring_history_and_reconciler_bounds(sessions_fixture):
    end = 7200
    assert history_result({"status": "success", "data": {"resultType": "matrix", "result": []}}, end) == {
        "state": "NO_DATA",
        "samples": 0,
        "score": None,
    }
    values = [[stamp, "1"] for stamp in range(end - WINDOW * STEP, end + STEP, STEP)]
    values[-1][1] = "NaN"
    with pytest.raises(ValueError):
        history_result({"status": "success", "data": {"resultType": "matrix", "result": [{"values": values}]}}, end)
    with pytest.raises(ValueError):
        history_result({"status": "success", "data": {"resultType": "matrix", "result": []}}, end + 1)

    client = AsyncMock()
    with pytest.raises(ValueError):
        await compare_temporal_projection(sessions_fixture, client, stale_seconds=0)
    with pytest.raises(ValueError):
        await compare_temporal_projection(sessions_fixture, client, limit=101)
    with pytest.raises(ValueError):
        await reconcile_unresolved_effects(sessions_fixture, SimulatorAdapter(sessions_fixture), limit=0)
    with pytest.raises(ValueError):
        await reconcile_unresolved_effects(sessions_fixture, SimulatorAdapter(sessions_fixture), limit=101)
    res = await reconcile_unresolved_effects(sessions_fixture, SimulatorAdapter(sessions_fixture), limit=10)
    assert res == {
        "scanned": 0,
        "next_cursor": None,
        "reconciled_verified": 0,
        "still_unresolved": 0,
        "needs_review": 0,
        "errors": 0,
        "provider_success_claimed": False,
    }
    assert get_settings().otel_metrics_endpoint == ""
