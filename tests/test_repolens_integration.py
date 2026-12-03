"""Automated tests for read-only OpsBlaze x RepoLens observability and evaluation."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.alert_triage import aggregate, metric_context, reference_decision
from backend.models import Base, Incident
from backend.operational_review import collect_evidence
from backend.repolens_monitoring import (
    REPOLENS_DEPENDENCIES,
    build_repolens_review_config,
    evaluate_repolens_scenario,
    propose_repolens_remediation,
    sanitize_and_check_secrets,
    validate_repolens_topology,
)
from backend.schemas import IncidentCreate
from backend.services import IdempotencyConflict, admit_incident
from backend.settings import Settings

INTEGRATION_DIR = Path(__file__).resolve().parents[1] / "docs/engineering/repolens-integration"


def test_source_bound_topology_validation() -> None:
    validated = validate_repolens_topology(REPOLENS_DEPENDENCIES)
    assert ["frontend", "backend"] in validated
    assert ["backend", "postgres"] in validated
    with pytest.raises(ValueError, match="self-dependency"):
        validate_repolens_topology([["backend", "backend"]])
    with pytest.raises(ValueError, match="duplicate"):
        validate_repolens_topology([["backend", "postgres"], ["backend", "postgres"]])
    with pytest.raises(ValueError, match="unknown"):
        validate_repolens_topology([["backend", "unverified_service"]])


def test_secret_canary_redaction_leaves_zero_exposures() -> None:
    raw = {
        "msg": "Bearer secret-token-value-12345 failed against https://user:pw1234@db.local/app",
        "canary": "OPSBLAZE_SECRET_CANARY_UNIT_42",
        "pem": "-----BEGIN " + "PRIVATE KEY-----",
    }
    first_pass = sanitize_and_check_secrets(raw)
    assert first_pass["secret_exposure_count"] >= 4
    recheck = sanitize_and_check_secrets(first_pass["sanitized"])
    assert recheck["secret_exposure_count"] == 0


@pytest.mark.asyncio
async def test_loopback_repolens_telemetry_collection_and_incident_isolation(tmp_path: Path) -> None:
    observed_at = datetime.now(UTC).isoformat()

    class MockTelemetryHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/api/v1/alerts":
                payload = {
                    "status": "success",
                    "data": {
                        "alerts": [
                            {
                                "labels": {
                                    "alertname": "BackendServerErrors",
                                    "severity": "warning",
                                    "service": "backend",
                                },
                                "state": "firing",
                                "activeAt": observed_at,
                            }
                        ]
                    },
                    "observed_at": observed_at,
                }
            elif parsed.path in {"/api/v1/query", "/loki/api/v1/query"}:
                stamp = float(qs.get("time", ["0"])[0]) if parsed.path == "/api/v1/query" else datetime.now(UTC).timestamp()
                payload = {
                    "status": "success",
                    "data": {"resultType": "vector", "result": [{"value": [stamp, "0.15"]}]},
                }
            else:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), MockTelemetryHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        cfg = build_repolens_review_config(
            base_url,
            base_url,
            source_id="repolens-test",
            tenant_id="tenant-repolens-qual",
        )
        obs = await collect_evidence(cfg, allow_loopback_http=True)
        decision = reference_decision(aggregate(obs), metric_context(obs))
        assert decision == "REVIEW_FIRING"
        assert "backend" in obs["service_evidence"]["services"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    db_file = tmp_path / "opsblaze_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(environment="development")
    client_key = f"rl-test-{uuid4().hex[:8]}"
    async with maker() as s1:
        inc1 = await admit_incident(
            s1, "tenant-repolens-qual", client_key, IncidentCreate(target_id="repolens:backend"), settings=settings
        )
    async with maker() as s2:
        inc2 = await admit_incident(
            s2, "tenant-repolens-qual", client_key, IncidentCreate(target_id="repolens:backend"), settings=settings
        )
    assert inc1.id == inc2.id
    with pytest.raises(IdempotencyConflict):
        async with maker() as s3:
            await admit_incident(
                s3, "tenant-repolens-qual", client_key, IncidentCreate(target_id="repolens:postgres"), settings=settings
            )
    async with maker() as s4:
        leaked = await s4.scalar(
            select(func.count()).select_from(Incident).where(Incident.tenant_id == "tenant-other")
        )
        assert int(leaked or 0) == 0
    await engine.dispose()


def test_frozen_16_scenarios_separation_and_evaluation() -> None:
    scenarios_doc = json.loads((INTEGRATION_DIR / "scenario_manifest.json").read_text(encoding="utf-8"))
    truth_doc = json.loads((INTEGRATION_DIR / "ground_truth_manifest.json").read_text(encoding="utf-8"))["ground_truth"]
    assert len(scenarios_doc["scenarios"]) == 16

    for sc in scenarios_doc["scenarios"]:
        sid = sc["scenario_id"]
        gt = truth_doc[sid]
        ev = evaluate_repolens_scenario(sc)
        assert ev["incident_detected"] is gt["expected_incident"], sid
        assert ev["abstained"] is gt["expected_abstain"], sid
        assert ev["unsupported_conclusion"] is False, sid
        if gt["expected_incident"]:
            assert ev["ranked_candidates"][0] in gt["expected_root_causes"], sid
            if gt["fault_category"] == "concurrent_fault":
                assert set(gt["expected_root_causes"]) <= set(ev["root_cause_candidates"])

    # Verify leaking ground truth into evaluator raises ValueError explicitly
    bad_input = dict(scenarios_doc["scenarios"][0], expected_incident=True)
    with pytest.raises(ValueError, match="leaked ground-truth"):
        evaluate_repolens_scenario(bad_input)


def test_remediation_proposals_never_auto_execute_and_refuse_unsafe_inputs() -> None:
    scenarios_doc = json.loads((INTEGRATION_DIR / "scenario_manifest.json").read_text(encoding="utf-8"))
    fault_ev = evaluate_repolens_scenario(scenarios_doc["scenarios"][1])  # S02_postgres_unavailable_and_recovery
    assert fault_ev["incident_detected"] is True

    valid = propose_repolens_remediation(
        fault_ev,
        actor_role="operator",
        actor_tenant_id="tenant-repolens-qual",
        target_tenant_id="tenant-repolens-qual",
        evidence_age_seconds=10.0,
    )
    assert valid["status"] == "PROPOSED_PENDING_HUMAN_APPROVAL"
    assert valid["auto_execute"] is False
    assert valid["promotion_eligible"] is False
    assert valid["execution_mode"] == "PROPOSAL_ONLY"
    assert valid["affected_service"] == "postgres"
    for key in (
        "supporting_evidence",
        "uncertainty_and_missing_evidence",
        "recovery_objective",
        "required_authorization",
        "expected_impact",
        "rollback_considerations",
        "post_recovery_verification",
    ):
        assert key in valid

    refusals = [
        ("TENANT_MISMATCH", propose_repolens_remediation(fault_ev, actor_role="operator", actor_tenant_id="other", target_tenant_id="tenant-repolens-qual", evidence_age_seconds=10)),
        ("INSUFFICIENT_AUTHORIZATION", propose_repolens_remediation(fault_ev, actor_role="viewer", actor_tenant_id="tenant-repolens-qual", target_tenant_id="tenant-repolens-qual", evidence_age_seconds=10)),
        ("STALE_EVIDENCE", propose_repolens_remediation(fault_ev, actor_role="operator", actor_tenant_id="tenant-repolens-qual", target_tenant_id="tenant-repolens-qual", evidence_age_seconds=900)),
        ("INCOMPLETE_TOPOLOGY", propose_repolens_remediation(fault_ev, actor_role="operator", actor_tenant_id="tenant-repolens-qual", target_tenant_id="tenant-repolens-qual", evidence_age_seconds=10, topology_complete=False)),
        ("AMBIGUOUS_OR_INSUFFICIENT_EVIDENCE", propose_repolens_remediation({**fault_ev, "ambiguous_service_identity": True}, actor_role="operator", actor_tenant_id="tenant-repolens-qual", target_tenant_id="tenant-repolens-qual", evidence_age_seconds=10)),
    ]
    for expected_reason, refused in refusals:
        assert refused["status"] == "REFUSED"
        assert refused["refusal_reason"] == expected_reason
        assert refused["auto_execute"] is False
        assert refused["promotion_eligible"] is False


def test_edge_provenance_and_live_observation_evaluation() -> None:
    from backend.repolens_monitoring import classify_edge_provenance, evaluate_repolens_live_observation

    edges = classify_edge_provenance(
        observed_services={"backend", "postgres"},
        unavailable_services={"loki"},
    )
    by_pair = {(row["caller"], row["dependency"]): row["provenance_state"] for row in edges}
    assert by_pair[("backend", "postgres")] == "observed"
    assert by_pair[("backend", "redis")] == "optional"
    assert by_pair[("backend", "loki")] == "unavailable"
    assert by_pair[("frontend", "backend")] == "configured"

    healthy_obs = {"service_evidence": {"services": {"backend": {"firing": 0, "signals": {"loki_errors": {"state": "WITHIN_THRESHOLD"}}}}}}
    benign = evaluate_repolens_live_observation("CASE-BENIGN", healthy_obs, health_status_code=200, readiness_status_code=200)
    assert benign["status"] == "NO_INCIDENT"
    assert benign["incident_detected"] is False

    abstained = evaluate_repolens_live_observation("CASE-COL-DOWN", healthy_obs, health_status_code=200, readiness_status_code=200, collector_available=False)
    assert abstained["status"] == "ABSTAIN"
    assert abstained["abstained"] is True

    degraded = evaluate_repolens_live_observation("CASE-DB-DOWN", healthy_obs, health_status_code=200, readiness_status_code=503)
    assert degraded["status"] == "INCIDENT_DETECTED"
    assert degraded["root_cause_candidates"] == ["postgres", "backend"]
