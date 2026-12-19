"""Defensive runtime hardening regression tests covering R01 through R11."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.runtime_causal import (
    _evidence_rows_to_records,
    inspect_operational_incident,
)
from backend.models import (
    DecisionAssessment,
    EffectReceipt,
    Evidence,
    IncidentPlan,
    ProbeCall,
    ProbeCapability,
)
from backend.probes.bounded_http import MAX_HTTP_BYTES, fetch_bounded_json
from backend.probes.operational_gateway import (
    invoke_operational_probe,
    recover_abandoned_reservations,
)
from backend.probes.operational_targets import (
    clear_operational_target_cache,
    get_operational_target,
    operational_registry_error,
)
from backend.probes.read_only_collectors import (
    collect_change_evidence,
    collect_http_health,
    collect_resource_queue_evidence,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident, request_cancellation
from backend.workbench import read_investigation


def _start_server(routes: dict) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args):
            return

        def do_GET(self):
            spec = routes.get(self.path)
            if callable(spec):
                spec(self)
                return
            if spec is None:
                self.send_response(404)
                self.end_headers()
                return
            code, body = spec
            raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


def _write_reg(tmp_path: Path, targets: list[dict], name: str = "targets.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps({"targets": targets}), encoding="utf-8")
    return p


@pytest.mark.asyncio
async def test_r01_bounded_http_rejects_oversized_incomplete_malformed_and_timeout():
    def _stream_oversized(h: BaseHTTPRequestHandler):
        h.send_response(200)
        h.send_header("Content-Type", "application/json")
        h.end_headers()
        chunk = b'{"status":"ok","pad":"' + (b"x" * 2048)
        for _ in range(10):
            try:
                h.wfile.write(chunk)
                h.wfile.flush()
            except OSError:
                break

    def _declared_oversized(h: BaseHTTPRequestHandler):
        h.send_response(200)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(MAX_HTTP_BYTES * 4))
        h.end_headers()

    def _incomplete(h: BaseHTTPRequestHandler):
        h.send_response(200)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", "200")
        h.end_headers()
        h.wfile.write(b'{"status":"ok"')
        h.wfile.flush()
        h.connection.close()

    def _slow(h: BaseHTTPRequestHandler):
        time.sleep(1.2)
        h.send_response(200)
        h.end_headers()

    srv, port = _start_server({
        "/stream-big": _stream_oversized,
        "/declared-big": _declared_oversized,
        "/incomplete": _incomplete,
        "/slow": _slow,
        "/bad-json": (200, b"{not json"),
        "/array": (200, b"[1,2,3]"),
        "/ok": (200, {"status": "ok", "healthy": True}),
    })
    try:
        r1 = await fetch_bounded_json(f"http://127.0.0.1:{port}/stream-big", timeout_s=1.0)
        assert r1.error == "OVERSIZED" and r1.body is None
        r2 = await fetch_bounded_json(f"http://127.0.0.1:{port}/declared-big", timeout_s=1.0)
        assert r2.error == "OVERSIZED" and r2.body is None
        r3 = await fetch_bounded_json(f"http://127.0.0.1:{port}/incomplete", timeout_s=1.0)
        assert r3.error in {"TRANSPORT", "MALFORMED"} and r3.body is None
        r4 = await fetch_bounded_json(f"http://127.0.0.1:{port}/slow", timeout_s=0.25)
        assert r4.error == "TIMEOUT" and r4.body is None
        r5 = await fetch_bounded_json(f"http://127.0.0.1:{port}/bad-json", timeout_s=1.0)
        assert r5.error == "MALFORMED" and r5.body is None
        r6 = await fetch_bounded_json(f"http://127.0.0.1:{port}/array", timeout_s=1.0)
        assert r6.error == "MALFORMED" and r6.body is None
        r7 = await fetch_bounded_json(f"http://127.0.0.1:{port}/ok", timeout_s=1.0)
        assert r7.error is None and r7.status_code == 200 and r7.body == {"status": "ok", "healthy": True}
    finally:
        srv.shutdown()


@pytest.mark.asyncio
async def test_r02_ambiguous_or_conflicting_health_never_confirms_no_fault(
    sessions_fixture, tmp_path, monkeypatch,
):
    srv, port = _start_server({
        "/empty": (200, {}),
        "/unknown-word": (200, {"status": "mystery"}),
        "/conflict": (200, {"status": "ok", "healthy": False}),
        "/ready-conflict": (200, {"status": "ready", "healthy": False}),
        "/ready-non-200": (404, {"status": "ready"}),
        "/ready": (200, {"status": "ready"}),
    })
    try:
        for path in ("/empty", "/unknown-word", "/conflict", "/ready-conflict", "/ready-non-200"):
            rec = await collect_http_health("svc", f"http://127.0.0.1:{port}{path}")
            assert rec.availability == "UNAVAILABLE"
            rep = analyze_operational_evidence([rec])
            assert rep.decision == "ABSTAIN"

        # Runtime check: ambiguous 200 {} must NOT trigger healthy early-stop or NO_FAULT_CONFIRMED.
        reg = _write_reg(tmp_path, [{
            "tenant_id": "t-r02", "target_id": "ambig-tgt",
            "health_endpoints": {"svc": f"http://127.0.0.1:{port}/empty"},
        }])
        monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
        clear_operational_target_cache()
        async with sessions_fixture() as s:
            inc = await admit_incident(s, "t-r02", "r02-ambig", IncidentCreate(target_id="ambig-tgt"))
        await inspect_operational_incident(sessions_fixture, "t-r02", inc.id)
        async with sessions_fixture() as s:
            wb = await read_investigation(s, "t-r02", inc.id, 3)
            assert wb["latest_assessment"]["reason"] == "INSUFFICIENT_EVIDENCE"
            assert wb["recommendations"] == []
            # R08: INSUFFICIENT_EVIDENCE must NOT be mapped to REFUTED!
            hyps = wb["steps"][-1]["competing_hypotheses"]
            assert any(h["status"] == "INSUFFICIENT_EVIDENCE" and h["role"] == "INSUFFICIENT_EVIDENCE" for h in hyps)
            assert not any(h["status"] == "REFUTED" for h in hyps)

        # RepoLens readiness confirms health with one probe and no separate boolean.
        reg_ok = _write_reg(tmp_path, [{
            "tenant_id": "t-r02", "target_id": "ok-tgt",
            "health_endpoints": {"svc": f"http://127.0.0.1:{port}/ready"},
            "config_endpoint": f"http://127.0.0.1:{port}/empty",
        }], name="ok.json")
        monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg_ok))
        clear_operational_target_cache()
        async with sessions_fixture() as s:
            inc_ok = await admit_incident(s, "t-r02", "r02-ok", IncidentCreate(target_id="ok-tgt"))
        await inspect_operational_incident(sessions_fixture, "t-r02", inc_ok.id)
        async with sessions_fixture() as s:
            wb_ok = await read_investigation(s, "t-r02", inc_ok.id, 3)
            assert wb_ok["latest_assessment"]["reason"] == "TARGET_ALREADY_HEALTHY"
            assert wb_ok["probe_budget"]["used"] == 1
            assert wb_ok["steps"][-1]["competing_hypotheses"] == []
            assert wb_ok["steps"][-1]["evidence"]
    finally:
        srv.shutdown()
        clear_operational_target_cache()


@pytest.mark.asyncio
async def test_r03_r10_preserves_timestamps_clock_skew_and_unmeasured_none_values(
    sessions_fixture, tmp_path, monkeypatch,
):
    future_ts = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    recent_err_ts = (datetime.now(UTC) - timedelta(seconds=15)).isoformat()
    srv, port = _start_server({
        "/health-skew": (200, {"status": "ok", "healthy": True, "observed_at": future_ts}),
        "/health-bad": (503, {"status": "degraded", "healthy": False, "error": "queue_overload"}),
        "/res-partial": (200, {"service": "orders", "pool_utilization": 0.92}),
        "/res-bad": (200, {"service": "orders", "cpu_utilization": 9.9}),
        "/logs": (200, {"service": "orders", "entries": [{"level": "ERROR", "category": "overload", "timestamp": recent_err_ts}]}),
    })
    try:
        # Clock skew > 30s into the future -> UNAVAILABLE (cannot spoof freshness).
        skew_rec = await collect_http_health("svc", f"http://127.0.0.1:{port}/health-skew")
        assert skew_rec.availability == "UNAVAILABLE"

        # Collectors never fabricate 0.0 for unmeasured metrics or False for missing booleans.
        res_rec = collect_resource_queue_evidence("orders", pool_utilization=0.92)
        assert res_rec.payload["pool_utilization"] == 0.92
        assert res_rec.payload["cpu_utilization"] is None
        assert res_rec.payload["memory_utilization"] is None
        assert collect_resource_queue_evidence("orders").availability == "UNAVAILABLE"
        assert collect_change_evidence("orders", change_detected=None, config_mismatch=None).availability == "UNAVAILABLE"

        # Persist and reconstruct through operational_gateway + runtime_causal:
        # unmeasured cpu/mem remain None (not 0.0), latency_ms and log timestamp survive round-trip.
        reg = _write_reg(tmp_path, [{
            "tenant_id": "t-r10", "target_id": "fid-tgt", "services": ["orders"],
            "health_endpoints": {"gateway": f"http://127.0.0.1:{port}/health-bad"},
            "dependencies": [["gateway", "orders"]],
            "resources_endpoint": f"http://127.0.0.1:{port}/res-partial",
            "logs_endpoint": f"http://127.0.0.1:{port}/logs",
        }])
        monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
        clear_operational_target_cache()
        cfg = get_operational_target("t-r10", "fid-tgt")
        assert cfg is not None
        async with sessions_fixture() as s:
            inc = await admit_incident(s, "t-r10", "r10-fid", IncidentCreate(target_id="fid-tgt"))
        await invoke_operational_probe(sessions_fixture, "t-r10", inc.id, 1, "ops.health", cfg)
        await invoke_operational_probe(sessions_fixture, "t-r10", inc.id, 2, "ops.resources", cfg)
        await invoke_operational_probe(sessions_fixture, "t-r10", inc.id, 3, "ops.logs", cfg)

        async with sessions_fixture() as s:
            rows = list((await s.scalars(select(Evidence).where(Evidence.incident_id == inc.id))).all())
        recs, corrupted = _evidence_rows_to_records(rows, expected_revision=cfg.revision)
        assert not corrupted
        h_rec = next(r for r in recs if r.source_kind == "service_health")
        r_rec = next(r for r in recs if r.source_kind == "resource_queue_metrics")
        l_rec = next(r for r in recs if r.source_kind == "application_logs")
        assert isinstance(h_rec.payload["latency_ms"], float)
        assert r_rec.payload["pool_utilization"] == 0.92
        assert r_rec.payload["cpu_utilization"] is None
        assert r_rec.payload["memory_utilization"] is None
        assert l_rec.payload["first_error_timestamp"] is not None

        # Tampering with target_id breaks embedded _m target hash binding!
        rows[0].target_id = "other-target"
        _, corrupted2 = _evidence_rows_to_records(rows, expected_revision=cfg.revision)
        assert str(rows[0].id) in corrupted2
    finally:
        srv.shutdown()
        clear_operational_target_cache()


@pytest.mark.asyncio
async def test_r05_r06_r07_r09_concurrency_cancellation_revocation_abandoned_recovery(
    sessions_fixture, tmp_path, monkeypatch,
):
    gate = threading.Event()
    entered = threading.Event()

    def _blocking_health(h: BaseHTTPRequestHandler):
        entered.set()
        gate.wait(timeout=3.0)
        raw = json.dumps({"status": "degraded", "healthy": False}).encode()
        h.send_response(503)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(raw)))
        h.end_headers()
        h.wfile.write(raw)

    srv, port = _start_server({
        "/slow-health": _blocking_health,
        "/fast-ok": (200, {"status": "ok", "healthy": True}),
    })
    reg = _write_reg(tmp_path, [
        {"tenant_id": "t-life", "target_id": "slow-tgt", "health_endpoints": {"svc": f"http://127.0.0.1:{port}/slow-health"}},
        {"tenant_id": "t-life", "target_id": "fast-tgt", "health_endpoints": {"svc": f"http://127.0.0.1:{port}/fast-ok"}},
    ])
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(reg))
    clear_operational_target_cache()
    try:
        slow_cfg = get_operational_target("t-life", "slow-tgt")
        fast_cfg = get_operational_target("t-life", "fast-tgt")
        assert slow_cfg and fast_cfg

        # R06 + R05: Start slow probe on slow-tgt; while in-flight, verify fast-tgt runs unblocked,
        # then revoke capability on slow-tgt before slow-tgt finishes -> late result cannot publish VALID!
        async with sessions_fixture() as s:
            inc_slow = await admit_incident(s, "t-life", "life-slow", IncidentCreate(target_id="slow-tgt"))
            inc_fast = await admit_incident(s, "t-life", "life-fast", IncidentCreate(target_id="fast-tgt"))

        task_slow = asyncio.create_task(
            invoke_operational_probe(sessions_fixture, "t-life", inc_slow.id, 1, "ops.health", slow_cfg)
        )
        for _ in range(40):
            if entered.is_set():
                break
            await asyncio.sleep(0.02)
        assert entered.is_set()

        # Unrelated target executes concurrently without being serialized by slow-tgt!
        t0 = time.perf_counter()
        res_fast = await invoke_operational_probe(sessions_fixture, "t-life", inc_fast.id, 1, "ops.health", fast_cfg)
        assert res_fast.outcome == "OK"
        assert (time.perf_counter() - t0) < 0.8

        # Revoke ProbeCapability mid-flight -> late publication must fail closed (UNAVAILABLE).
        async with sessions_fixture.begin() as s:
            cap = await s.scalar(select(ProbeCapability).where(ProbeCapability.incident_id == inc_slow.id))
            assert cap is not None
            cap.revoked_at = datetime.now(UTC)
        gate.set()
        res_slow = await task_slow
        assert res_slow.outcome == "UNAVAILABLE"
        assert "AUTHORITY_REVOKED" in res_slow.excerpt

        # R06: Cancelled incident cannot acquire authoritative results.
        async with sessions_fixture() as s:
            inc_cancel = await admit_incident(s, "t-life", "life-cancel", IncidentCreate(target_id="fast-tgt"))
        async with sessions_fixture() as s:
            await request_cancellation(s, "t-life", inc_cancel.id, inc_cancel.status_version)
        await inspect_operational_incident(sessions_fixture, "t-life", inc_cancel.id)
        async with sessions_fixture() as s:
            assert await s.scalar(select(func.count()).select_from(DecisionAssessment).where(DecisionAssessment.incident_id == inc_cancel.id)) == 0
            assert await s.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == inc_cancel.id)) == 0

        # R07: Abandoned RESERVED reservation -> deterministically terminalized, never duplicated.
        async with sessions_fixture() as s:
            inc_ab = await admit_incident(s, "t-life", "life-abandoned", IncidentCreate(target_id="fast-tgt"))
        old_time = datetime.now(UTC) - timedelta(seconds=30)
        abandoned_call_id = uuid4()
        async with sessions_fixture.begin() as s:
            inc_row = await s.get(type(inc_ab), inc_ab.id)
            inc_row.probe_used = 1
            s.add(ProbeCall(
                id=abandoned_call_id, incident_id=inc_ab.id, step_no=1,
                catalog_id="ops.health", outcome="RESERVED", evidence_id=None, created_at=old_time,
            ))
        rec1 = await recover_abandoned_reservations(sessions_fixture, "t-life", inc_ab.id, wait=False)
        rec2 = await recover_abandoned_reservations(sessions_fixture, "t-life", inc_ab.id, wait=False)
        assert rec1 == 1 and rec2 == 0
        async with sessions_fixture() as s:
            call_after = await s.get(ProbeCall, abandoned_call_id)
            assert call_after.outcome == "UNAVAILABLE" and call_after.evidence_id is not None
            ev_after = await s.get(Evidence, call_after.evidence_id)
            assert ev_after.validity == "INVALID" and "ABANDONED" in ev_after.redacted_excerpt

        # R09: Workbench refuses to project recommendations when assessment is NOT READ_ONLY_RECOMMENDATION.
        async with sessions_fixture() as s:
            inc_r09 = await admit_incident(s, "t-life", "life-r09", IncidentCreate(target_id="fast-tgt"))
        await inspect_operational_incident(sessions_fixture, "t-life", inc_r09.id)
        async with sessions_fixture() as s:
            wb = await read_investigation(s, "t-life", inc_r09.id, 3)
            assert wb["recommendations"] == []
            assert await s.scalar(select(func.count()).select_from(IncidentPlan).where(IncidentPlan.incident_id == inc_r09.id)) == 0
            assert await s.scalar(select(func.count()).select_from(EffectReceipt).where(EffectReceipt.incident_id == inc_r09.id)) == 0
    finally:
        gate.set()
        srv.shutdown()
        clear_operational_target_cache()


def test_r04_r11_registry_rejects_invalid_schemas_duplicates_and_unbound_postgres(tmp_path, monkeypatch):
    bad_cases = [
        # Unknown top-level key
        {"targets": [], "extra": 1},
        # Unknown target key
        {"targets": [{"tenant_id": "t", "target_id": "a", "health_endpoints": {"s": "http://127.0.0.1:8000/h"}, "bogus": True}]},
        # Duplicate (tenant_id, target_id)
        {"targets": [
            {"tenant_id": "t", "target_id": "dup", "health_endpoints": {"s": "http://127.0.0.1:8000/h"}},
            {"tenant_id": "t", "target_id": "dup", "health_endpoints": {"s": "http://127.0.0.1:8001/h"}},
        ]},
        # Undeclared dependency service
        {"targets": [{
            "tenant_id": "t", "target_id": "a",
            "health_endpoints": {"gw": "http://127.0.0.1:8000/h"},
            "dependencies": [["gw", "undeclared_svc"]],
        }]},
        # PostgreSQL without postgres_database
        {"targets": [{
            "tenant_id": "t", "target_id": "a",
            "health_endpoints": {"gw": "http://127.0.0.1:8000/h"},
            "postgres_service": "pg",
        }]},
        # PostgreSQL with both dsn_env and control_plane=true
        {"targets": [{
            "tenant_id": "t", "target_id": "a",
            "health_endpoints": {"gw": "http://127.0.0.1:8000/h"},
            "postgres_service": "pg", "postgres_database": "appdb",
            "postgres_dsn_env": "OPSBLAZE_OPS_PG_APP", "postgres_control_plane": True,
        }]},
        # Bad postgres_dsn_env prefix (prevents reading arbitrary env vars like OPSBLAZE_LOCAL_TOKEN)
        {"targets": [{
            "tenant_id": "t", "target_id": "a",
            "health_endpoints": {"gw": "http://127.0.0.1:8000/h"},
            "postgres_service": "pg", "postgres_database": "appdb",
            "postgres_dsn_env": "OPSBLAZE_DATABASE_URL",
        }]},
        # Exceeds MAX_HEALTH_SERVICES (8)
        {"targets": [{
            "tenant_id": "t", "target_id": "a",
            "health_endpoints": {f"s{i}": f"http://127.0.0.1:8000/h{i}" for i in range(9)},
        }]},
    ]
    for idx, doc in enumerate(bad_cases):
        p = tmp_path / f"bad-{idx}.json"
        p.write_text(json.dumps(doc), encoding="utf-8")
        monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(p))
        clear_operational_target_cache()
        assert get_operational_target("t", "a") is None
        assert get_operational_target("t", "dup") is None
        assert operational_registry_error() is not None

    # Valid postgres target with dedicated OPSBLAZE_OPS_PG_* env var passes cleanly.
    good = _write_reg(tmp_path, [{
        "tenant_id": "t", "target_id": "a", "services": ["orders"],
        "health_endpoints": {"gw": "http://127.0.0.1:8000/h"},
        "postgres_service": "pg", "postgres_database": "target_app_db",
        "postgres_dsn_env": "OPSBLAZE_OPS_PG_TARGET_APP",
        "dependencies": [["gw", "orders"], ["orders", "pg"]],
    }], name="good.json")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(good))
    clear_operational_target_cache()
    cfg = get_operational_target("t", "a")
    assert cfg is not None and cfg.postgres_database == "target_app_db" and len(cfg.revision) == 12
    assert operational_registry_error() is None
    clear_operational_target_cache()
