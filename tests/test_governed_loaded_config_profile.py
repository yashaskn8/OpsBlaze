"""Actual loaded local configuration compared against an independent registry pin."""

import json
import threading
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
from backend.probes.operational_targets import (
    clear_operational_target_cache,
    get_operational_target,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.workbench import read_investigation


@pytest.mark.parametrize("case", ["mismatch", "matched", "wrong_service", "missing_revision", "missing_time", "stale", "legacy"])
async def test_loaded_config_profile_compares_actual_loaded_revision(tmp_path, monkeypatch, sessions_fixture, case):
    # Owned application loaded this concrete file; the registry's desired
    # revision is separate from the application and its self-reported flags.
    loaded_file = tmp_path / "service-config.json"
    loaded_file.write_text(json.dumps({"revision": "release-2" if case == "matched" else "release-1"}))
    loaded = json.loads(loaded_file.read_text())["revision"]
    owner_expected = "release-2"
    captured = (datetime.now(UTC) - timedelta(seconds=600 if case == "stale" else 1)).isoformat()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path == "/health":
                data = {"status": "healthy"}
            elif self.path == "/config":
                # Deliberately contradictory legacy flags and alleged pin:
                # the new declared profile must ignore them, not accept them
                # as proof of a mismatch, change event or desired revision.
                data = {
                    "service": "other" if case == "wrong_service" else "api",
                    "loaded_revision": loaded,
                    "observed_at": captured,
                    "current_version": loaded, "pinned_version": "caller-suggested",
                    "change_detected": False, "config_mismatch": case == "matched",
                }
                if case == "missing_revision":
                    data.pop("loaded_revision")
                if case == "missing_time":
                    data.pop("observed_at")
            else:
                self.send_error(404)
                return
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    config = {
        "tenant_id": "config-team", "target_id": "local-app",
        "health_endpoints": {"api": url + "/health"}, "services": ["other"],
        "config_endpoint": url + "/config",
    }
    if case != "legacy":
        config["config_measurement_profile"] = {
            "profile": "loaded_revision_v1", "service": "api", "expected_revision": owner_expected,
        }
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"targets": [config]}))
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(registry))
    clear_operational_target_cache()
    try:
        cfg = get_operational_target("config-team", "local-app")
        assert cfg is not None
        async with sessions_fixture() as session:
            incident = await admit_incident(session, "config-team", case, IncidentCreate(target_id="local-app"))
        assert await inspect_operational_incident(sessions_fixture, "config-team", incident.id) == "ABSTAINED"
        if case == "legacy":
            assert requests == ["/health"]
            async with sessions_fixture() as session:
                assessment = await session.scalar(select(DecisionAssessment).where(
                    DecisionAssessment.incident_id == incident.id,
                ))
                assert assessment.reason == "TARGET_ALREADY_HEALTHY"
            return
        assert requests == ["/health", "/config"]
        async with sessions_fixture() as session:
            calls = list((await session.scalars(select(ProbeCall).where(
                ProbeCall.incident_id == incident.id,
            ).order_by(ProbeCall.step_no))).all())
            assert [c.catalog_id for c in calls] == ["ops.health", "ops.config"]
            row = await session.get(Evidence, calls[-1].evidence_id)
            assert len(row.redacted_excerpt.encode()) <= 512
            rows, corrupted = _evidence_rows_to_records(
                [row], expected_revision=cfg.revision, expected_target_id=cfg.target_id,
                expected_target_config=cfg,
            )
            assert not corrupted and len(rows) == 1
            rec = rows[0]
            assert rec.target_service == "api" and rec.target_version == cfg.revision
            if case in {"mismatch", "matched", "stale"}:
                assert rec.payload["config_measurement_available"] is True
                assert rec.payload["expected_loaded_revision"] == owner_expected
                assert rec.payload["observed_loaded_revision"] == loaded
                assert rec.payload["config_mismatch"] is (case != "matched")
                assert not rec.payload.get("change_detected")
                assert rec.payload.get("changed_at") is None
                assert rec.freshness() == ("STALE" if case == "stale" else "FRESH")
            else:
                assert rec.availability == "UNAVAILABLE"
                assert "observed_loaded_revision" not in rec.payload
            assessment = await session.scalar(select(DecisionAssessment).where(
                DecisionAssessment.incident_id == incident.id,
            ))
            step = await session.scalar(select(HypothesisStep).where(HypothesisStep.incident_id == incident.id))
            scoped = [h for h in step.competing_hypotheses
                      if h.get("scope") == "observed_local_loaded_revision_mismatch"]
            if case == "mismatch":
                assert len(scoped) == 1 and scoped[0]["cause"] == "configuration_mismatch"
                assert scoped[0]["status"] == "SUPPORTED" and scoped[0]["incident_cause_certificate"] is False
                assert not step.cause_scores
            else:
                assert not scoped
            assert assessment.reason not in ("READ_ONLY_RECOMMENDATION", "TARGET_ALREADY_HEALTHY")
            view = await read_investigation(session, "config-team", incident.id, 3)
            assert not view["recommendations"]
            displayed = [h for h in view["steps"][-1]["competing_hypotheses"]
                         if h.get("scope") == "observed_local_loaded_revision_mismatch"]
            if case == "mismatch":
                assert len(displayed) == 1 and displayed[0]["role"] == "SYMPTOM"
                assert displayed[0]["supporting_evidence_ids"] == [str(row.id)]
            else:
                assert not displayed
            assert await session.scalar(select(IncidentPlan.id).where(IncidentPlan.incident_id == incident.id)) is None
    finally:
        clear_operational_target_cache()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize("profile", [
    {"profile": "loaded_revision_v1", "service": "foreign", "expected_revision": "r2"},
    {"profile": "loaded_revision_v1", "service": "api", "expected_revision": "../r2"},
    {"profile": "loaded_revision_v1", "service": "api", "expected_revision": "r2",
     "endpoint": "http://127.0.0.1:2/not-registered"},
])
def test_loaded_revision_profile_cannot_expand_registered_authority(profile):
    from backend.probes.operational_targets import _parse_entry

    with pytest.raises(ValueError):
        _parse_entry({
            "tenant_id": "t", "target_id": "s",
            "health_endpoints": {"api": "http://127.0.0.1:1/health"},
            "config_endpoint": "http://127.0.0.1:1/config",
            "config_measurement_profile": profile,
        }, "development")


def test_loaded_revision_comparison_validates_compact_pin_and_exact_equality():
    from backend.investigator.runtime_causal import _registered_config_payload
    from backend.probes.operational_targets import (
        ConfigMeasurementProfile,
        OperationalTargetConfig,
    )

    cfg = OperationalTargetConfig(
        "t", "target", "generic", {"api": "http://127.0.0.1:1/health"}, (),
        revision="a"*12, config_endpoint="http://127.0.0.1:1/config",
        config_measurement_profile=ConfigMeasurementProfile("loaded_revision_v1", "api", "R2"),
    )
    raw = {"cp": "loaded_revision_v1", "pr": "R2", "lr": "r2", "mismatch": True}
    normalized = _registered_config_payload(raw, cfg)
    assert normalized["observed_loaded_revision"] == "r2" and normalized["config_mismatch"] is True
    for unexplained in (
        {"pr": "r2"}, {"mismatch": False}, {"lr": "R2"}, {"lr": " R2"},
        {"changed": True}, {"ca": "2027-01-01T00:00:00+00:00"},
    ):
        assert _registered_config_payload(raw | unexplained, cfg) is None


def test_mixed_scoped_root_without_noncertificate_flag_cannot_attach_recovery():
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

    supported, ignored = str(uuid4()), str(uuid4())
    roots = (
        {"service": "local", "fault_class": "configuration_mismatch", "scope": "unknown-scope"},
        {"service": "separate", "fault_class": "database_contention"},
    )
    hypotheses = tuple(CompetingHypothesis(
        hypothesis_id=service, service=service, fault_class=cause,
        role="ROOT_CAUSE", ordinal_score=5.0, supporting_evidence_ids=(ref,),
        contradictory_evidence_ids=(), missing_evidence_kinds=(),
        temporal_precedence="generic", rationale="controlled observation",
    ) for service, cause, ref in (
        ("local", "configuration_mismatch", ignored), ("separate", "database_contention", supported),
    ))
    recs = tuple(RecoveryRecommendation(
        target_service=h.service, fault_class=h.fault_class,
        action_objective="operator review", supporting_evidence_ids=h.supporting_evidence_ids,
        required_authorization="owner", rollback_plan="none", postcondition_checks=(), auto_execute=False,
    ) for h in hypotheses)
    report = InvestigationReport(
        decision="RECOMMEND_RECOVERY", root_causes=roots, contributing_factors=(), symptoms=(),
        hypotheses=hypotheses, recommendations=recs, multi_fault_detected=True,
        abstention_reasons=(), evidence_summary={}, temporal_relations=(), dependency_edges=(),
    )
    assert _actionable_report_roots(report) == (roots[1],)
    projected = _report_to_workbench_hypotheses(report, target_id="target", allow_recommendations=True)
    assert projected[0]["role"] == "INSUFFICIENT_EVIDENCE" and "recommendation" not in projected[0]
    assert projected[1]["role"] == "ROOT_CAUSE" and projected[1]["recommendation"]["target_service"] == "separate"
