"""Real local bounded queue admission measured via existing read-only resources source."""
import json
import queue
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import select

from backend.investigator.runtime_causal import (
    _evidence_rows_to_records,
    inspect_operational_incident,
)
from backend.models import (
    DecisionAssessment,
    Evidence,
    HypothesisStep,
    IncidentPlan,
    ProbeCall,
)
from backend.probes.operational_gateway import invoke_operational_probe
from backend.probes.operational_targets import (
    clear_operational_target_cache,
    get_operational_target,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.workbench import read_investigation


@pytest.fixture
def live_queue(tmp_path, monkeypatch):
    servers = []

    def start(case, *, profile):
        # Consume only a pre-existing captured observation on GET. No target
        # actions occur in the governed OpsBlaze collector.
        bounded = queue.Queue(maxsize=2 if case in {"failure", "malformed", "missing", "stale", "wrong_service"} else 4)
        bounded.put(1)
        blocked = failed = 0
        bounded.put(2)
        attempts = 2
        wait_ms = 0.0
        if bounded.full():
            attempts += 1
            blocked += 1
            started = time.monotonic_ns()
            try:
                bounded.put(3, timeout=0.005)
            except queue.Full:
                failed += 1
            wait_ms = (time.monotonic_ns() - started) / 1_000_000
        data = {
            "service": "queue-api", "queue_capacity": bounded.maxsize,
            "queue_depth": bounded.qsize(), "queue_wait_ms": wait_ms,
            "enqueue_attempt_count": attempts, "blocked_enqueue_count": blocked,
            "failed_enqueue_count": failed,
            "observed_at": (datetime.now(UTC) - timedelta(seconds=600 if case == "stale" else 1)).isoformat(),
        }
        if case == "malformed":
            data["failed_enqueue_count"] = attempts + 1
        elif case == "missing":
            data.pop("failed_enqueue_count")
        elif case == "wrong_service":
            data["service"] = "other"
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                if self.path == "/health":
                    body = {"status": "healthy"}
                elif self.path == "/resources":
                    body = data
                else:
                    self.send_error(404)
                    return
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread))
        url = f"http://127.0.0.1:{server.server_address[1]}"
        config = {
            "tenant_id": "queue-team", "target_id": "queue-service",
            "health_endpoints": {"queue-api": url + "/health"},
            "services": ["other"], "resources_endpoint": url + "/resources",
        }
        if profile:
            config["resource_measurement_profile"] = {
                "profile": "bounded_queue_outcomes_v1", "service": "queue-api",
            }
        path = tmp_path / "registry.json"
        path.write_text(json.dumps({"targets": [config]}), encoding="utf-8")
        monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(path))
        clear_operational_target_cache()
        return requests, failed

    try:
        yield start
    finally:
        clear_operational_target_cache()
        for server, thread in servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


async def test_historical_resources_receipt_omits_terminal_counter(live_queue, sessions_fixture):
    requests, failed = live_queue("failure", profile=False)
    assert failed == 1
    cfg = get_operational_target("queue-team", "queue-service")
    async with sessions_fixture() as session:
        inc = await admit_incident(session, "queue-team", "before", IncidentCreate(target_id="queue-service"))
    result = await invoke_operational_probe(sessions_fixture, "queue-team", inc.id, 1, "ops.resources", cfg)
    assert result.outcome == "OK" and requests == ["/resources"]
    assert json.loads(result.excerpt).get("qf") is None
    # Prior generic threshold cannot identify the terminal admission failure
    # of a genuinely small bounded queue.
    assert json.loads(result.excerpt)["sat"] is False


@pytest.mark.parametrize("case", ["failure", "correct", "malformed", "missing", "stale", "wrong_service"])
async def test_registered_profile_preserves_queue_and_diagnosis(live_queue, sessions_fixture, case):
    requests, actual_failed = live_queue(case, profile=True)
    cfg = get_operational_target("queue-team", "queue-service")
    assert cfg is not None
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "queue-team", case, IncidentCreate(target_id="queue-service"))
    assert await inspect_operational_incident(sessions_fixture, "queue-team", incident.id) == "ABSTAINED"
    assert requests == ["/health", "/resources"]
    async with sessions_fixture() as session:
        calls = list((await session.scalars(select(ProbeCall).where(
            ProbeCall.incident_id == incident.id,
        ).order_by(ProbeCall.step_no))).all())
        assert [c.catalog_id for c in calls] == ["ops.health", "ops.resources"]
        evidence = await session.get(Evidence, calls[-1].evidence_id)
        records, corrupted = _evidence_rows_to_records(
            [evidence], expected_revision=cfg.revision, expected_target_id=cfg.target_id,
            expected_target_config=cfg,
        )
        assert not corrupted and len(records) == 1
        record = records[0]
        assessment = await session.scalar(select(DecisionAssessment).where(
            DecisionAssessment.incident_id == incident.id,
        ))
        step = await session.scalar(select(HypothesisStep).where(HypothesisStep.incident_id == incident.id))
        scoped = [h for h in step.competing_hypotheses if h.get("scope") == "observed_local_queue_admission_failure"]
        if case in {"failure", "correct", "stale"}:
            assert record.payload["failed_enqueue_count"] == actual_failed
            assert record.payload["queue_capacity"] == (4 if case == "correct" else 2)
            assert record.freshness() == ("STALE" if case == "stale" else "FRESH")
        else:
            assert record.availability == "UNAVAILABLE"
            assert "failed_enqueue_count" not in record.payload
        if case == "failure":
            assert len(scoped) == 1 and scoped[0]["cause"] == "resource_pressure"
            assert scoped[0]["status"] == "SUPPORTED"
            assert not scoped[0]["incident_cause_certificate"]
            assert not step.cause_scores
        else:
            assert not scoped
        if case != "correct":
            assert assessment.reason != "TARGET_ALREADY_HEALTHY"
        assert assessment.reason != "READ_ONLY_RECOMMENDATION"
        view = await read_investigation(session, "queue-team", incident.id, 3)
        assert not view["recommendations"]
        shown = [h for h in view["steps"][-1]["competing_hypotheses"]
                 if h.get("scope") == "observed_local_queue_admission_failure"]
        if case == "failure":
            assert len(shown) == 1 and shown[0]["status"] == "SUPPORTED"
            assert shown[0]["role"] == "SYMPTOM" and shown[0]["incident_cause_certificate"] is False
            assert shown[0]["supporting_evidence_ids"] == [str(evidence.id)]
        else:
            assert not shown
        assert await session.scalar(select(IncidentPlan.id).where(IncidentPlan.incident_id == incident.id)) is None


def test_bounded_queue_ingestion_replay_parity():
    from backend.investigator.evidence_model import build_evidence_record
    from backend.investigator.local_measurements import (
        classify_pinned_local_measurement,
    )
    from backend.probes.operational_targets import (
        bounded_queue_measurement,
        compact_bounded_queue_measurement,
    )

    now = datetime.now(UTC)
    source = {
        "queue_capacity": 2, "enqueue_attempt_count": 3, "blocked_enqueue_count": 1,
        "failed_enqueue_count": 1, "queue_depth": 2, "queue_wait_ms": 0.00001,
    }
    for mutation, acceptable in (
        ({}, True), ({"queue_capacity": 0}, False), ({"enqueue_attempt_count": 0}, False),
        ({"queue_depth": 1}, False), ({"failed_enqueue_count": True}, False),
        ({"blocked_enqueue_count": 4}, False), ({"failed_enqueue_count": 2}, False),
        ({"queue_wait_ms": 0.0}, False), ({"queue_wait_ms": float("nan")}, False),
    ):
        raw = source | mutation
        compact = compact_bounded_queue_measurement(raw)
        assert (compact is not None) is acceptable
        if acceptable:
            normalized = bounded_queue_measurement(compact, compact=True)
            assert normalized == raw
            record = build_evidence_record(
                source_kind="resource_queue_metrics", target_service="api", source_id="queue-source",
                payload=normalized | {"saturated": True}, observed_at=now, ingested_at=now,
            )
            result = classify_pinned_local_measurement(record)
            assert result.status == "POSITIVE"
            # An inconsistent supplied saturation flag is not terminal evidence.
            inconsistent = build_evidence_record(
                source_kind="resource_queue_metrics", target_service="api", source_id="queue-source",
                payload=normalized | {"saturated": False}, observed_at=now, ingested_at=now,
            )
            assert classify_pinned_local_measurement(inconsistent).status == "INVALID"


@pytest.mark.parametrize("mutation", [
    {"profile": "wrong", "service": "api"},
    {"profile": "bounded_queue_outcomes_v1", "service": "foreign"},
    {"profile": "bounded_queue_outcomes_v1", "service": "api", "endpoint": "http://127.0.0.1:2/other"},
])
def test_queue_profile_cannot_expand_existing_registered_authority(mutation):
    from backend.probes.operational_targets import _parse_entry

    target = {
        "tenant_id": "t", "target_id": "local",
        "health_endpoints": {"api": "http://127.0.0.1:1/health"},
        "resources_endpoint": "http://127.0.0.1:1/resources",
        "resource_measurement_profile": mutation,
    }
    with pytest.raises(ValueError):
        _parse_entry(target, "development")


@pytest.mark.parametrize("scope_summary", [
    {"root_set_scope": "observed_dependency_rejection_incomplete_cause",
     "root_set_complete": False, "unresolved_observed_dependency_rejections": ["local"]},
    {"root_set_scope": "observed_direct_transition_incomplete_cause",
     "root_set_complete": False, "unresolved_direct_measurement_transitions": ["local"]},
    {"observation_roster_scope": "prospectively_declared_current_local_measurements"},
    {"required_probe_observation_complete": False},
])
def test_incomplete_dependency_cause_cannot_publish_recovery_even_with_root_shape(scope_summary):
    from uuid import uuid4

    from backend.investigator.causal_engine import (
        CompetingHypothesis,
        InvestigationReport,
        RecoveryRecommendation,
    )
    from backend.investigator.runtime_causal import (
        _actionable_report_roots,
        _report_to_workbench_hypotheses,
    )

    eid = str(uuid4())
    hyp = CompetingHypothesis(
        hypothesis_id="typed", service="root", fault_class="resource_pressure",
        role="ROOT_CAUSE", ordinal_score=5.0, supporting_evidence_ids=(eid,),
        contradictory_evidence_ids=(), missing_evidence_kinds=(), temporal_precedence="typed",
        rationale="measured typed observation",
    )
    recommendation = RecoveryRecommendation(
        target_service="root", fault_class="resource_pressure", action_objective="review",
        supporting_evidence_ids=(eid,), required_authorization="operator",
        rollback_plan="no action", postcondition_checks=(), auto_execute=False,
    )
    report = InvestigationReport(
        decision="RECOMMEND_RECOVERY",
        root_causes=({"service": "root", "fault_class": "resource_pressure", "ordinal_score": 5.0},),
        contributing_factors=(), symptoms=(), hypotheses=(hyp,), recommendations=(recommendation,),
        multi_fault_detected=False, abstention_reasons=(),
        evidence_summary=scope_summary,
        temporal_relations=(), dependency_edges=(),
    )
    assert not _actionable_report_roots(report)
    projected = _report_to_workbench_hypotheses(report, target_id="target", allow_recommendations=True)
    assert projected[0]["supporting_evidence_ids"] == [eid]
    assert "recommendation" not in projected[0]
