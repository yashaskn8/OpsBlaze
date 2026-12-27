"""Real gateway/persistence route with a controlled failing health collector."""
import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.investigator import runtime_causal
from backend.models import EffectReceipt, Evidence, IncidentPlan, ProbeCall, ProbeCapability
from backend.probes import operational_gateway
from backend.probes.operational_targets import clear_operational_target_cache
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import get_settings
from backend.workbench import read_investigation
from tests.test_runtime_causal_integration import _start_mock_service


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,followup", [("deadline", True), ("budget", False), ("unexpected_failure", False), ("revoked", False),
     ("missing_receipt", False), ("corrupted_receipt", False), ("inner_timeout", False)])
async def test_unavailable_health_preserves_safe_runtime_evidence_gap(
    sessions_fixture, tmp_path, monkeypatch, mode, followup,
):
    state = {"readiness_status": None,
             "runtime": {"service": "api", "process_running": False, "schema_present": True,
                         "observed_at": datetime.now(UTC).isoformat()}}
    srv, port = _start_mock_service(state)
    url = f"http://127.0.0.1:{port}"
    registry = tmp_path / "runtime.json"
    registry.write_text(json.dumps({"targets": [{
        "tenant_id": "t-runtime", "target_id": "service",
        "health_endpoints": {"api": url + "/readiness"},
        "runtime_diagnostics": {"service": "api", "endpoint": url + "/runtime", "database_engine": "sqlite"},
        "logs_endpoint": url + "/logs",
    }]}), encoding="utf-8")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(registry))
    clear_operational_target_cache()
    if mode == "budget":
        monkeypatch.setattr(get_settings(), "max_probe_calls_per_incident", 1)

    native_collect = operational_gateway._collect_operational_payload
    start = perf_counter()
    trace = []
    async def collect(sessions, catalog_id, cfg, collected, timeout_ms):
        trace.append((catalog_id, timeout_ms))
        if catalog_id == "ops.health":
            if mode in {"deadline", "budget", "missing_receipt", "corrupted_receipt"}:
                # Force the actual existing outer collection deadline, not a fabricated probe receipt.
                await asyncio.sleep(60)
            elif mode == "inner_timeout":
                raise TimeoutError("unrelated nested collection failure")
            elif mode == "revoked":
                async with sessions() as session:
                    async with session.begin():
                        cap = await session.scalar(select(ProbeCapability).where(
                            ProbeCapability.catalog_id == "ops.health", ProbeCapability.tenant_id == "t-runtime"))
                        assert cap is not None
                        cap.revoked_at = datetime.now(UTC)
                raise RuntimeError("authority changed during the read")
            else:
                raise ValueError("controlled unexpected collector failure")
        return await native_collect(sessions, catalog_id, cfg, collected, timeout_ms)
    monkeypatch.setattr(operational_gateway, "_collect_operational_payload", collect)
    if mode in {"missing_receipt", "corrupted_receipt"}:
        native_invoke = runtime_causal.invoke_operational_probe
        async def invoke(sessions, tenant, ident, step, catalog, cfg):
            observed = await native_invoke(sessions, tenant, ident, step, catalog, cfg)
            if catalog == "ops.health":
                if mode == "missing_receipt":
                    return replace(observed, evidence_id=uuid4())
                async with sessions() as session:
                    async with session.begin():
                        row = await session.get(Evidence, observed.evidence_id)
                        assert row is not None
                        row.sha256 = "0" * 64
            return observed
        monkeypatch.setattr(runtime_causal, "invoke_operational_probe", invoke)
    try:
        async with sessions_fixture() as session:
            incident = await admit_incident(session, "t-runtime", "runtime-gap", IncidentCreate(target_id="service"))
        assert await runtime_causal.inspect_operational_incident(sessions_fixture, "t-runtime", incident.id) == "ABSTAINED"
        async with sessions_fixture() as session:
            calls = list(await session.scalars(select(ProbeCall).where(
                ProbeCall.incident_id == incident.id).order_by(ProbeCall.step_no)))
            by_probe = {}
            for call in calls:
                row = await session.get(Evidence, call.evidence_id)
                assert row is not None
                by_probe[call.catalog_id] = (call.outcome, row.validity, json.loads(row.redacted_excerpt).get("why"))
            wb = await read_investigation(session, "t-runtime", incident.id, 3)
            assert not list(await session.scalars(select(IncidentPlan).where(IncidentPlan.incident_id == incident.id)))
            assert not list(await session.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == incident.id)))
        print("stage", mode, "elapsed", round(perf_counter()-start, 3), "collect", trace,
              "persisted", by_probe, "assessment", wb["latest_assessment"]["reason"], flush=True)
        want = ["ops.health", "ops.runtime"] if followup else ["ops.health"]
        assert list(by_probe) == want
        assert by_probe["ops.health"][0:2] == ("UNAVAILABLE", "INVALID")
        expected_reason = ("COLLECTION_TIMEOUT" if mode in {"deadline", "budget", "missing_receipt", "corrupted_receipt"} else
                           "AUTHORITY_REVOKED" if mode == "revoked" else "COLLECTION_FAILED")
        assert by_probe["ops.health"][2] == expected_reason
        if mode == "corrupted_receipt":
            assert wb["latest_assessment"]["reason"] == "HASH_MISMATCH"
        assert not wb["recommendations"]
        assert not [h for h in wb["steps"][-1]["competing_hypotheses"] if h.get("role") == "ROOT_CAUSE"]
    finally:
        clear_operational_target_cache()
        srv.shutdown()
