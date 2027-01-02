"""Matched real runtime/gateway qualification for required-observation scheduling."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from backend.investigator import runtime_causal as runtime
from backend.models import (
    DecisionAssessment,
    EffectReceipt,
    HypothesisStep,
    IncidentPlan,
    ProbeCall,
)
from backend.probes import operational_gateway as gateway
from backend.probes.operational_targets import clear_operational_target_cache
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import get_settings


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["resource_fault", "resource_clean", "resource_unavailable", "resource_stale"])
async def test_health_witness_beats_unrelated_diagnostics_at_equal_probe_budget(
    sessions_fixture, tmp_path, monkeypatch, case
):
    tenant, target_id = "witness-priority", "api-stack"
    root = "http://127.0.0.1:9"
    registry = tmp_path / "targets.json"
    registry.write_text(json.dumps({"targets": [{
        "tenant_id": tenant, "target_id": target_id,
        "health_endpoints": {"api": root + "/health"},
        "resources_endpoint": root + "/resources",
        "runtime_diagnostics": {"service": "api", "endpoint": root + "/runtime", "database_engine": "sqlite"},
    }]}))
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(registry))
    clear_operational_target_cache()
    monkeypatch.setattr(get_settings(), "max_probe_calls_per_incident", 2)

    async def collect(_sessions, catalog_id, _target, collected, _timeout_ms):
        kind = gateway.OPS_KIND[catalog_id]
        if catalog_id == "ops.health":
            return {"kind": kind, "services": {"api": {"s":"D", "c":503, "e":"queue overload"}}}, "VALID", collected
        if catalog_id == "ops.runtime":
            return {"kind": kind, "service": "api", "process_running": True, "schema_present": True, "database_engine": "sqlite"}, "VALID", collected
        if catalog_id == "ops.resources":
            if case == "resource_unavailable":
                return {"kind": kind, "status": "UNAVAILABLE", "why": "COLLECTION_FAILED"}, "INVALID", collected
            observed = datetime(2026, 1, 1, tzinfo=UTC) if case == "resource_stale" else collected
            saturated = case != "resource_clean"
            return {"kind": kind, "service": "api", "sat": saturated, "cpu": .99 if saturated else .15}, "VALID", observed
        raise AssertionError(catalog_id)

    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    try:
        async with sessions_fixture() as s:
            incident = await admit_incident(s, tenant, "witness-test", IncidentCreate(target_id=target_id))
        assert await runtime.inspect_operational_incident(sessions_fixture, tenant, incident.id) == "ABSTAINED"
        async with sessions_fixture() as s:
            calls = list(await s.scalars(select(ProbeCall).where(ProbeCall.incident_id == incident.id).order_by(ProbeCall.step_no)))
            assessment = await s.scalar(select(DecisionAssessment).where(DecisionAssessment.incident_id == incident.id))
            step = await s.scalar(select(HypothesisStep).where(HypothesisStep.incident_id == incident.id))
            assert not list(await s.scalars(select(IncidentPlan).where(IncidentPlan.incident_id == incident.id)))
            assert not list(await s.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == incident.id)))
        assert assessment is not None and step is not None
        roots = [h["cause"] for h in step.competing_hypotheses if h["role"] == "ROOT_CAUSE"]
        print(case, [c.catalog_id for c in calls], assessment.reason, roots)
        assert [c.catalog_id for c in calls] == ["ops.health", "ops.resources"]
        if case == "resource_fault":
            assert assessment.reason == "READ_ONLY_RECOMMENDATION"
            assert roots == ["resource_pressure"]
        else:
            assert assessment.reason != "READ_ONLY_RECOMMENDATION"
            assert not roots
    finally:
        clear_operational_target_cache()
