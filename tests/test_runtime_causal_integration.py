"""End-to-end runtime integration tests for governed causal operational investigation."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.api import app
from backend.database import get_session
from backend.investigator.runtime_causal import inspect_operational_incident
from backend.models import (
    ContextManifest,
    EffectReceipt,
    Evidence,
    ExperienceCapsule,
    ExperienceConsent,
    IncidentPlan,
    OperationalLesson,
    OutcomeRevision,
    ProbeCall,
    SimulatorTarget,
    TenantExperienceConsent,
)
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_gateway import invoke_operational_probe
from backend.probes.operational_targets import (
    clear_operational_target_cache,
    get_operational_target,
)
from backend.routing.decision import select_route
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings, get_settings
from backend.workbench import read_investigation


def _start_mock_service(state: dict) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args):
            return

        def _send(self, code: int, body: dict):
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/health/gateway":
                if state.get("stale_ts"):
                    self._send(500, {"status": "unhealthy", "healthy": False, "observed_at": state["stale_ts"]})
                    return
                if not state.get("payments_up", True) or state.get("config_mismatch", False):
                    self._send(503, {
                        "status": "degraded", "healthy": False,
                        "dependency": "unavailable" if not state.get("payments_up", True) else "ok",
                        "error": "config_mismatch" if state.get("config_mismatch", False) else "",
                    })
                    return
                self._send(200, {"status": "ok", "healthy": True})
                return
            if self.path == "/health/payments":
                if not state.get("payments_up", True):
                    self.connection.close()
                    return
                self._send(200, {"status": "ok", "healthy": True})
                return
            if self.path == "/config":
                mismatch = bool(state.get("config_mismatch", False))
                self._send(200, {
                    "service": "orders",
                    "change_detected": mismatch,
                    "change_type": "config",
                    "pinned_version": "v1",
                    "current_version": "v2-drift" if mismatch else "v1",
                    "config_mismatch": mismatch,
                })
                return
            if self.path == "/logs":
                entries = [{"level": "ERROR", "category": "config_mismatch"}] * 4 if state.get("config_mismatch") else [{"level": "INFO", "msg": "ok"}]
                self._send(200, {"service": "orders", "entries": entries})
                return
            if self.path == "/readiness":
                if state.get("readiness_status") is None:
                    self.connection.close()
                else:
                    self._send(state["readiness_status"], {"status": "not_ready"})
                return
            if self.path == "/runtime":
                if state.get("runtime_drop_once"):
                    state["runtime_drop_once"] = False
                    self.connection.close()
                    return
                if state.get("runtime_first"):
                    self._send(200, state.pop("runtime_first"))
                    return
                self._send(200, state["runtime"])
                return
            self._send(404, {"error": "not_found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def _write_registry(tmp_path: Path, tenant_id: str, target_id: str, port: int) -> Path:
    reg = tmp_path / "ops-targets.json"
    reg.write_text(json.dumps({
        "targets": [{
            "tenant_id": tenant_id,
            "target_id": target_id,
            "service_archetype": "edge-gateway",
            "services": ["orders"],
            "health_endpoints": {
                "gateway": f"http://127.0.0.1:{port}/health/gateway",
                "payments": f"http://127.0.0.1:{port}/health/payments",
            },
            "dependencies": [["gateway", "payments"]],
            "config_endpoint": f"http://127.0.0.1:{port}/config",
            "logs_endpoint": f"http://127.0.0.1:{port}/logs",
        }],
    }), encoding="utf-8")
    return reg


def test_operational_target_registry_rejects_unsafe_urls_and_enforces_tenant_scope(tmp_path, monkeypatch):
    clear_operational_target_cache()
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({
        "targets": [{
            "tenant_id": "t1", "target_id": "svc",
            "health_endpoints": {"svc": "http://example.com/health"},
        }]
    }), encoding="utf-8")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(bad))
    assert get_operational_target("t1", "svc") is None

    good = _write_registry(tmp_path, "t1", "orders-stack", 9999)
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(good))
    clear_operational_target_cache()
    assert get_operational_target("t1", "orders-stack") is not None
    assert get_operational_target("other-tenant", "orders-stack") is None
    clear_operational_target_cache()


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "running", "schema", "source", "budget", "calls", "expected"), [
    (503, True, False, "fresh", 3, 2, "sqlite_schema"),
    (None, False, True, "fresh", 3, 2, "service_process_stopped"),
    (None, True, True, "fresh", 3, 2, None),
    (None, False, False, "fresh", 3, 2, None),
    (503, False, True, "fresh", 3, 2, None),
    (503, True, False, "always-stale", 3, 3, None),
    (503, True, False, "stale-first", 3, 3, "sqlite_schema"),
    (503, True, False, "stale-resume", 3, 3, "sqlite_schema"),
    (503, True, False, "transport-first", 3, 3, "sqlite_schema"),
    (503, True, False, "stale-first", 2, 2, None),
    (503, True, False, "wrong-service", 3, 2, None),
])
async def test_runtime_diagnostics_require_scoped_corroboration(
    sessions_fixture, tmp_path, monkeypatch, status, running, schema, source, budget, calls, expected,
):
    now = datetime.now(UTC)
    state = {
        "readiness_status": status,
        "runtime": {
            "service": "other" if source == "wrong-service" else "api",
            "process_running": running,
            "schema_present": schema,
            "observed_at": now.isoformat(),
        },
    }
    stale = {**state["runtime"], "observed_at": (now - timedelta(seconds=60)).isoformat()}
    if source == "always-stale":
        state["runtime"] = stale
    elif source in ("stale-first", "stale-resume"):
        state["runtime_first"] = stale
    elif source == "transport-first":
        state["runtime_drop_once"] = True
    srv, port = _start_mock_service(state)
    url = f"http://127.0.0.1:{port}"
    reg = tmp_path / "runtime.json"
    reg.write_text(json.dumps({"targets": [{
        "tenant_id": "t-runtime", "target_id": "service",
        "health_endpoints": {"api": url + "/readiness"},
        "runtime_diagnostics": {"service": "api", "endpoint": url + "/runtime", "database_engine": "sqlite"},
    }]}), encoding="utf-8")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
    monkeypatch.setenv("OPSBLAZE_MAX_PROBE_CALLS_PER_INCIDENT", str(budget))
    get_settings.cache_clear()
    clear_operational_target_cache()
    try:
        async with sessions_fixture() as session:
            incident = await admit_incident(session, "t-runtime", "runtime-case", IncidentCreate(target_id="service"))
        if source == "stale-resume":
            config = get_operational_target("t-runtime", "service")
            assert config is not None
            await invoke_operational_probe(sessions_fixture, "t-runtime", incident.id, 1, "ops.health", config)
            stale_result = await invoke_operational_probe(
                sessions_fixture, "t-runtime", incident.id, 2, "ops.runtime", config,
            )
            assert stale_result.outcome == "UNAVAILABLE"
        assert await inspect_operational_incident(sessions_fixture, "t-runtime", incident.id) == "ABSTAINED"
        async with sessions_fixture() as session:
            report = await read_investigation(session, "t-runtime", incident.id, budget)
            probe_calls = (await session.scalars(select(ProbeCall).where(
                ProbeCall.incident_id == incident.id,
            ).order_by(ProbeCall.step_no))).all()
        assert [call.catalog_id for call in probe_calls] == ["ops.health", *(["ops.runtime"] * (calls - 1))]
        root = [h for h in report["steps"][-1]["competing_hypotheses"] if h.get("role") == "ROOT_CAUSE"]
        if expected:
            assert report["latest_assessment"]["reason"] == "READ_ONLY_RECOMMENDATION"
            assert [h["cause"] for h in root] == [expected]
            assert set(root[0]["supporting_evidence_ids"]) == {
                str(probe_calls[0].evidence_id), str(probe_calls[-1].evidence_id),
            }
            assert all(not r["auto_execute"] for r in report["recommendations"])
        else:
            assert report["latest_assessment"]["reason"] == "INSUFFICIENT_EVIDENCE"
            assert not root and not report["recommendations"]
    finally:
        clear_operational_target_cache()
        get_settings.cache_clear()
        srv.shutdown()


@pytest.mark.asyncio
async def test_governed_causal_runtime_persists_hypotheses_recommendations_and_replays_idempotently(
    sessions_fixture, tmp_path, monkeypatch,
):
    state = {"payments_up": False, "config_mismatch": False}
    srv, port = _start_mock_service(state)
    reg = _write_registry(tmp_path, "t-ops", "orders-stack", port)
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
    clear_operational_target_cache()
    try:
        async with sessions_fixture() as session:
            inc = await admit_incident(session, "t-ops", "dep-outage-1", IncidentCreate(target_id="orders-stack"))

        route = await select_route(sessions_fixture, "t-ops", inc.id)
        assert route is not None
        assert route.route == "RUNBOOK"
        assert route.context_features["target_kind"] == "operational"
        assert route.context_features["selected_strategy"] == "CAUSAL_OPERATIONAL"

        outcome = await inspect_operational_incident(sessions_fixture, "t-ops", inc.id)
        # Always hands off to human review; external effects remain disabled.
        assert outcome == "ABSTAINED"

        # Replay/retry idempotency: running a second time reuses persisted ProbeCalls without extra budget!
        async with sessions_fixture() as session:
            ev_before = await session.scalar(select(func.count()).select_from(Evidence).where(Evidence.incident_id == inc.id))
            calls_before = await session.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == inc.id))
        outcome_retry = await inspect_operational_incident(sessions_fixture, "t-ops", inc.id)
        assert outcome_retry == "ABSTAINED"
        async with sessions_fixture() as session:
            ev_after = await session.scalar(select(func.count()).select_from(Evidence).where(Evidence.incident_id == inc.id))
            calls_after = await session.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == inc.id))
            assert ev_after == ev_before
            assert calls_after == calls_before
            # Zero external plans or effect receipts!
            assert await session.scalar(select(func.count()).select_from(IncidentPlan).where(IncidentPlan.incident_id == inc.id)) == 0
            assert await session.scalar(select(func.count()).select_from(EffectReceipt).where(EffectReceipt.incident_id == inc.id)) == 0

            # Workbench read_investigation exposes persisted hypotheses & evidence-linked recommendations!
            wb = await read_investigation(session, "t-ops", inc.id, 3)
            assert wb is not None
            assert wb["latest_assessment"]["reason"] == "READ_ONLY_RECOMMENDATION"
            assert wb["latest_assessment"]["outcome"] == "ABSTAINED"
            assert len(wb["recommendations"]) >= 1
            rec = wb["recommendations"][0]
            assert rec["target_service"] == "payments"
            assert rec["fault_class"] == "dependency_unavailable"
            assert rec["auto_execute"] is False
            assert len(rec["supporting_evidence_ids"]) >= 1
            # Cross-tenant isolation on workbench read:
            assert await read_investigation(session, "other-tenant", inc.id, 3) is None

        # Verify through actual HTTP /v1/incidents/{id}/investigation endpoint too!
        settings = Settings(local_token="ops-tok-12345678", max_probe_calls_per_incident=3)

        async def _override_session():
            async with sessions_fixture() as s:
                yield s

        monkeypatch.setitem(app.dependency_overrides, get_session, _override_session)
        monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as hc:
            r_ok = await hc.get(
                f"/v1/incidents/{inc.id}/investigation",
                headers={"X-Tenant-Id": "t-ops", "X-OpsBlaze-Token": settings.local_token},
            )
            r_cross = await hc.get(
                f"/v1/incidents/{inc.id}/investigation",
                headers={"X-Tenant-Id": "t-other", "X-OpsBlaze-Token": settings.local_token},
            )
        assert r_ok.status_code == 200
        assert r_ok.json()["recommendations"][0]["target_service"] == "payments"
        assert r_cross.status_code == 404
    finally:
        srv.shutdown()
        clear_operational_target_cache()


@pytest.mark.asyncio
async def test_stale_evidence_abstains_and_validated_memory_respects_consent_controls(
    sessions_fixture, tmp_path, monkeypatch,
):
    now = datetime.now(UTC)
    state = {"payments_up": True, "config_mismatch": False, "stale_ts": (now - timedelta(minutes=20)).isoformat()}
    srv, port = _start_mock_service(state)
    reg = _write_registry(tmp_path, "t-mem", "cfg-stack", port)
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
    clear_operational_target_cache()
    try:
        # 1. Stale telemetry -> safe abstention, zero recommendations.
        async with sessions_fixture() as session:
            stale_inc = await admit_incident(session, "t-mem", "stale-1", IncidentCreate(target_id="cfg-stack"))
        await inspect_operational_incident(sessions_fixture, "t-mem", stale_inc.id)
        async with sessions_fixture() as session:
            wb = await read_investigation(session, "t-mem", stale_inc.id, 3)
            assert wb["latest_assessment"]["reason"] == "STALE_EVIDENCE"
            assert wb["recommendations"] == []

        # 2. Seed a consented, outcome-verified operational lesson (CHECK_VERSION) and verify retrieval!
        state["stale_ts"] = None
        state["config_mismatch"] = True
        async with sessions_fixture() as session:
            seed_inc = await admit_incident(session, "t-mem", "seed-lesson", IncidentCreate(target_id="cfg-stack"))
        target_digest = hashlib.sha256(b"t-mem:cfg-stack").hexdigest()
        async with sessions_fixture.begin() as session:
            ev_id = uuid4()
            excerpt = '{"healthy":true}'
            session.add(Evidence(
                id=ev_id, tenant_id="t-mem", incident_id=seed_inc.id, target_id="cfg-stack",
                source="simulator.health", source_version="simulator-v1",
                observed_at=now - timedelta(minutes=1), captured_at=now - timedelta(minutes=1),
                expires_at=now + timedelta(days=7),
                sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
                redacted_excerpt=excerpt, classification="INTERNAL", validity="VALID",
            ))
            out_id = uuid4()
            session.add(OutcomeRevision(
                id=out_id, tenant_id="t-mem", incident_id=seed_inc.id, revision=1,
                label="VERIFIED", witness_source="SIMULATOR_WITNESS", observed_version=2, reason="verified",
            ))
            session.add(ExperienceConsent(
                incident_id=seed_inc.id, tenant_id="t-mem", epoch=1, allowed=True, decided_at=now,
            ))
            await session.flush()
            cap_id = uuid4()
            session.add(ExperienceCapsule(
                id=cap_id, tenant_id="t-mem", incident_id=seed_inc.id, outcome_revision_id=out_id,
                consent_epoch=1, tenant_consent_epoch=0, target_digest=target_digest,
                evidence_ids=[str(ev_id)], status="VALID", expires_at=now + timedelta(days=7),
            ))
            await session.flush()
            lesson_id = uuid4()
            session.add(OperationalLesson(
                id=lesson_id, tenant_id="t-mem", source_capsule_id=cap_id, source_outcome_id=out_id,
                target_digest=target_digest, rule_id="CHECK_VERSION",
                summary_redacted="Require a matching target version before the proposed simulator change.",
                target_family="simulator", policy_id="deterministic-v1",
                consent_epoch=1, status="ACTIVE", version=2,
                valid_from=now - timedelta(minutes=1), valid_until=now + timedelta(days=5),
            ))

        async with sessions_fixture() as session:
            cfg_inc = await admit_incident(session, "t-mem", "cfg-live-1", IncidentCreate(target_id="cfg-stack"))
        await inspect_operational_incident(sessions_fixture, "t-mem", cfg_inc.id, allow_memory=True)
        async with sessions_fixture() as session:
            manifest = await session.scalar(select(ContextManifest).where(ContextManifest.incident_id == cfg_inc.id))
            assert manifest is not None
            assert manifest.memory_mode == "VALIDATED_LESSONS"
            assert str(lesson_id) in manifest.lesson_ids
            wb = await read_investigation(session, "t-mem", cfg_inc.id, 3)
            assert wb["recommendations"][0]["fault_class"] == "configuration_mismatch"

        # 3. Revoke tenant consent -> memory must NOT be retrieved on next incident!
        async with sessions_fixture.begin() as session:
            session.add(TenantExperienceConsent(tenant_id="t-mem", epoch=1, allowed=False, decided_at=now))
        async with sessions_fixture() as session:
            rev_inc = await admit_incident(session, "t-mem", "cfg-revoked-1", IncidentCreate(target_id="cfg-stack"))
        await inspect_operational_incident(sessions_fixture, "t-mem", rev_inc.id, allow_memory=True)
        async with sessions_fixture() as session:
            rev_manifest = await session.scalar(select(ContextManifest).where(ContextManifest.incident_id == rev_inc.id))
            assert rev_manifest is not None
            assert rev_manifest.memory_mode == "NO_MEMORY"
            assert rev_manifest.lesson_ids == []
    finally:
        srv.shutdown()
        clear_operational_target_cache()


@pytest.mark.asyncio
async def test_simulator_baseline_fallback_and_probe_budget_enforcement(sessions_fixture, tmp_path, monkeypatch):
    # Simulator target continues using simulator route & baseline unaffected.
    async with sessions_fixture.begin() as session:
        session.add(SimulatorTarget(tenant_id="t-sim", target_id="checkout", healthy=False, version=1))
    async with sessions_fixture() as session:
        sim_inc = await admit_incident(session, "t-sim", "sim-1", IncidentCreate(target_id="checkout"))
    route = await select_route(sessions_fixture, "t-sim", sim_inc.id)
    assert route is not None
    assert route.route == "RUNBOOK"
    assert "target_kind" not in (route.context_features or {})

    # Operational probe gateway rejects unallowlisted probe names and out-of-order steps.
    srv, port = _start_mock_service({"payments_up": True})
    reg = _write_registry(tmp_path, "t-sim", "op-tgt", port)
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
    clear_operational_target_cache()
    try:
        cfg = get_operational_target("t-sim", "op-tgt")
        assert cfg is not None
        async with sessions_fixture() as session:
            op_inc = await admit_incident(session, "t-sim", "op-1", IncidentCreate(target_id="op-tgt"))
        with pytest.raises(ProbeDenied):
            await invoke_operational_probe(sessions_fixture, "t-sim", op_inc.id, 1, "ops.arbitrary_shell", cfg)
        with pytest.raises(ProbeDenied):
            await invoke_operational_probe(sessions_fixture, "t-sim", op_inc.id, 2, "ops.health", cfg)
    finally:
        srv.shutdown()
        clear_operational_target_cache()
