"""Matched topology-witness scheduling through native gateway and persistence."""
from __future__ import annotations

import json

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
@pytest.mark.parametrize("case", ["cascade", "independent_typed", "missing_topology", "healthy_caller", "unrelated",
     "limited_budget", "runtime_indispensable"])
async def test_connected_generic_failure_needs_topology_before_claiming_independent_root(
    sessions_fixture, tmp_path, monkeypatch, case
):
    tenant, target_id = "topology-test", "service-stack"
    root_url = "http://127.0.0.1:9"
    edges = [["web", "config"]] if case != "unrelated" else [["worker", "config"]]
    registry = tmp_path / "targets.json"
    registry.write_text(json.dumps({"targets": [{
        "tenant_id": tenant, "target_id": target_id,
        "health_endpoints": {name: root_url + "/health/" + name for name in ("web", "config", "worker")},
        "dependencies": edges,
        "config_endpoint": root_url + "/config",
        "runtime_diagnostics": {"service": "worker", "endpoint": root_url + "/runtime", "database_engine": "sqlite"},
    }]}))
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(registry))
    clear_operational_target_cache()
    monkeypatch.setattr(get_settings(), "max_probe_calls_per_incident", 2 if case == "limited_budget" else 3)

    async def collect(_sessions, catalog_id, _target, collected, _timeout_ms):
        kind = gateway.OPS_KIND[catalog_id]
        if catalog_id == "ops.health":
            web = {"s": "H", "c": 200} if case == "healthy_caller" else {"s": "D", "c": 503}
            if case == "independent_typed":
                web["e"] = "config mismatch"
            return {"kind": kind, "services": {
                "web": web, "config": {"s": "D", "c": 503, "e": "config mismatch"},
                "worker": {"s": "D", "c": 503} if case == "runtime_indispensable" else {"s": "H", "c": 200},
            }}, "VALID", collected
        if catalog_id == "ops.runtime":
            return {"kind": kind, "service": "worker", "process_running": True,
                    "schema_present": case != "runtime_indispensable", "database_engine": "sqlite"}, "VALID", collected
        if catalog_id == "ops.config":
            return {"kind": kind, "service": "config", "changed": True, "mismatch": True,
                    "ct": "config", "from": "v1", "to": "v2"}, "VALID", collected
        if catalog_id == "ops.dependencies":
            if case == "missing_topology":
                return {"kind": kind, "status": "UNAVAILABLE", "why": "COLLECTION_FAILED"}, "INVALID", collected
            return {"kind": kind, "prov": "registry", "edges": edges}, "VALID", collected
        raise AssertionError(catalog_id)

    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    try:
        async with sessions_fixture() as session:
            incident = await admit_incident(session, tenant, "topology-budget", IncidentCreate(target_id=target_id))
        assert await runtime.inspect_operational_incident(sessions_fixture, tenant, incident.id) == "ABSTAINED"
        async with sessions_fixture() as session:
            calls = list(await session.scalars(select(ProbeCall).where(ProbeCall.incident_id == incident.id).order_by(ProbeCall.step_no)))
            assessment = await session.scalar(select(DecisionAssessment).where(DecisionAssessment.incident_id == incident.id))
            step = await session.scalar(select(HypothesisStep).where(HypothesisStep.incident_id == incident.id))
            assert not list(await session.scalars(select(IncidentPlan).where(IncidentPlan.incident_id == incident.id)))
            assert not list(await session.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == incident.id)))
        assert assessment is not None and step is not None
        roots = {(h["service"], h["cause"]) for h in step.competing_hypotheses if h["role"] == "ROOT_CAUSE"}
        order = [call.catalog_id for call in calls]
        print(case, order, assessment.reason, roots)
        typed = ("config", "configuration_mismatch")
        if case == "cascade":
            assert order == ["ops.health", "ops.config", "ops.dependencies"]
            assert roots == {typed}
            assert assessment.reason == "READ_ONLY_RECOMMENDATION"
        elif case == "missing_topology":
            assert order == ["ops.health", "ops.config", "ops.dependencies"]
            assert assessment.reason != "READ_ONLY_RECOMMENDATION"
            assert not roots
        elif case == "limited_budget":
            assert order == ["ops.health", "ops.config"]
            assert assessment.reason == "INSUFFICIENT_EVIDENCE"
            assert not roots
        elif case == "runtime_indispensable":
            assert order == ["ops.health", "ops.config", "ops.runtime"]
            assert assessment.reason == "INSUFFICIENT_EVIDENCE"
            assert not roots
            # The direct schema witness was not skipped in favor of the graph;
            # its evidence and specific hypothesis survive the withheld root set.
            assert any(h["service"] == "worker" and h["cause"] == "sqlite_schema"
                       and len(h["supporting_evidence_ids"]) >= 2
                       for h in step.competing_hypotheses)
        elif case == "independent_typed":
            assert roots == {typed, ("web", "configuration_mismatch")}
        elif case == "healthy_caller":
            assert roots == {typed}
        else:
            assert roots == {typed, ("web", "application_failure")}
    finally:
        clear_operational_target_cache()
