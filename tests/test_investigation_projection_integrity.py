"""Independent persisted-state controls through the real investigation read boundary."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.models import DecisionAssessment, Evidence, HypothesisStep
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.workbench import read_investigation


@pytest.mark.parametrize("case", [
    "intact", "unbound_step", "newer_step", "digest", "outcome", "foreign_reference",
    "missing_reference", "invalid_reference", "expired", "stale", "wrong_target",
    "hash_mismatch", "unsupported_hypothesis", "different_service",
])
async def test_recommendation_must_match_the_latest_complete_evidence_basis(sessions_fixture, case):
    now = datetime.now(UTC)
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "own", "projection", IncidentCreate(target_id="orders"))
    ref = uuid4()
    other = uuid4()
    excerpt = "recorded observation"
    references = [str(ref)]
    recommendation_references = [str(ref)]
    additional = case in {"foreign_reference", "missing_reference", "invalid_reference"}
    if additional:
        references.append(str(other))
        recommendation_references.append(str(other))
    async with sessions_fixture.begin() as session:
        session.add(Evidence(
            id=ref, tenant_id="own", incident_id=incident.id,
            target_id="other-service" if case == "wrong_target" else "orders",
            source="ops.health", source_version="operational-v1", validity="VALID",
            classification="INTERNAL", sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
            redacted_excerpt="different observation" if case == "hash_mismatch" else excerpt,
            observed_at=now - timedelta(hours=1) if case == "stale" else now,
            expires_at=now - timedelta(seconds=1) if case == "expired" else now + timedelta(hours=1),
        ))
        if case in {"foreign_reference", "invalid_reference"}:
            session.add(Evidence(
                id=other, tenant_id="other" if case == "foreign_reference" else "own",
                incident_id=incident.id, target_id="orders", source="ops.health",
                source_version="operational-v1",
                validity="INVALID" if case == "invalid_reference" else "VALID",
                classification="INTERNAL", sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
                redacted_excerpt=excerpt, observed_at=now,
            ))
        recommendation = {
            "target_service": "another-service" if case == "different_service" else "orders",
            "fault_class": "application_failure", "action_objective": "Review recorded failure",
            "supporting_evidence_ids": recommendation_references,
            "required_authorization": "Human approval", "rollback_plan": "Review only",
            "postcondition_checks": [], "auto_execute": False,
        }
        hypotheses = [{
            "cause": "application_failure", "service": "orders", "role": "ROOT_CAUSE",
            "status": "CANDIDATE" if case == "unsupported_hypothesis" else "SUPPORTED",
            "supporting_evidence_ids": references, "counter_evidence_ids": [],
            "recommendation": recommendation,
        }]
        session.add(HypothesisStep(
            incident_id=incident.id, id=uuid4(), step_no=1, model_id="causal-engine-v1",
            prompt_version="causal-v1", decision="CAUSAL_RECOMMENDATION_READY",
            probe_id="ops.health", evidence_ids=references, cause_scores={},
            competing_hypotheses=hypotheses,
        ))
        if case == "newer_step":
            session.add(HypothesisStep(
                incident_id=incident.id, id=uuid4(), step_no=2, model_id="causal-engine-v1",
                prompt_version="causal-v1", decision="CONTINUE", probe_id="ops.health",
                evidence_ids=[], cause_scores={}, competing_hypotheses=[],
            ))
        digest = hashlib.sha256(json.dumps(references, separators=(",", ":")).encode()).hexdigest()
        session.add(DecisionAssessment(
            id=uuid4(), tenant_id="own", incident_id=incident.id,
            step_no=2 if case == "unbound_step" else 1, feature_version="operational-causal-v1",
            threshold_version="UNCALIBRATED-causal-gates-v1", risk_score=100,
            evidence_digest="0" * 64 if case == "digest" else digest,
            reason="READ_ONLY_RECOMMENDATION",
            outcome="APPROVED" if case == "outcome" else "ABSTAINED",
        ))
    async with sessions_fixture() as session:
        result = await read_investigation(session, "own", incident.id, 3)
        assert bool(result["recommendations"]) == (case == "intact")
        assert not result["dependency_impact"]
        if additional or case in {"expired", "wrong_target", "hash_mismatch"}:
            hyp = result["steps"][0]["competing_hypotheses"][0]
            assert hyp["status"] == "INSUFFICIENT_EVIDENCE"
            assert hyp["role"] == "INSUFFICIENT_EVIDENCE"
            assert result["steps"][0]["incomplete_evidence"]
        if case == "hash_mismatch":
            assert result["steps"][0]["evidence"][0]["redacted_excerpt"] == "[UNVERIFIED_REDACTED]"
        if case == "intact":
            assert result["recommendations"][0]["supporting_evidence_ids"] == references
            assert result["recommendations"][0]["auto_execute"] is False


@pytest.mark.parametrize("status,role,support,counter", [
    ("SUPPORTED", "ROOT_CAUSE", [], []),
    ("REFUTED", "REFUTED", [], [str(uuid4())]),
    ("SUPPORTED", "ROOT_CAUSE", [str(uuid4())], []),
])
def test_hypothesis_with_no_complete_basis_is_uncertain(status, role, support, counter):
    from backend.workbench import project_hypotheses

    result, incomplete = project_hypotheses([{
        "cause": "application_failure", "service": "orders", "role": role,
        "status": status, "supporting_evidence_ids": support, "counter_evidence_ids": counter,
    }], set())
    assert incomplete
    assert result[0]["status"] == result[0]["role"] == "INSUFFICIENT_EVIDENCE"


async def test_recent_decision_has_priority_when_history_exhausts_reference_budget(sessions_fixture, monkeypatch):
    from backend import workbench

    async with sessions_fixture() as session:
        incident = await admit_incident(session, "own", "priority", IncidentCreate(target_id="orders"))
    now = datetime.now(UTC)
    refs = [uuid4() for _ in range(3)]
    async with sessions_fixture.begin() as session:
        for ref in refs:
            session.add(Evidence(
                id=ref, tenant_id="own", incident_id=incident.id, target_id="orders",
                source="simulator.health", source_version="simulator-v1", validity="VALID",
                classification="INTERNAL", sha256="a"*64, redacted_excerpt="observation", observed_at=now,
            ))
        for step_no, ids in [(1, refs[:2]), (2, refs[2:])]:
            session.add(HypothesisStep(
                id=uuid4(), incident_id=incident.id, step_no=step_no, model_id="deterministic",
                prompt_version="none", decision="CONTINUE", probe_id="simulator.health",
                evidence_ids=[str(ref) for ref in ids], cause_scores={},
            ))
    monkeypatch.setattr(workbench, "MAX_EVIDENCE_REFS", 2)
    async with sessions_fixture() as session:
        result = await read_investigation(session, "own", incident.id, 3)
    first, latest = result["steps"]
    assert first["step_no"] == 1 and first["incomplete_evidence"]
    assert latest["step_no"] == 2 and not latest["incomplete_evidence"]
    assert [record["id"] for record in latest["evidence"]] == [str(refs[2])]
