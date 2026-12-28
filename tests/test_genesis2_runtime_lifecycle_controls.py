"""Additional real local persistence and partial-runtime lifecycle contracts."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.investigator import runtime_causal as runtime
from backend.memory.lessons import LESSON_RULES, retrieve_active_lessons
from backend.models import (
    DecisionAssessment,
    Evidence,
    ExperienceCapsule,
    ExperienceConsent,
    Incident,
    OperationalLesson,
    OutcomeRevision,
    ProbeCall,
    TenantExperienceConsent,
)
from backend.probes import operational_gateway as gateway
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_targets import clear_operational_target_cache
from backend.schemas import IncidentCreate
from backend.services import admit_incident, request_cancellation
from backend.settings import get_settings
from tests.test_genesis2_runtime_receipt_scope import (
    NOW,
    REV,
    TARGET,
    TENANT,
    _receipt,
    _setup,
    _snapshot,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing_registry", "revision_mismatch"])
async def test_unavailable_registration_never_reserves_or_publishes_hypotheses(
    sessions_fixture, tmp_path, monkeypatch, failure,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch)
    expected = None
    if failure == "missing_registry":
        (tmp_path / "target.json").unlink()
        clear_operational_target_cache()
    else:
        expected = "different-expected-revision"
    assert await runtime.inspect_operational_incident(
        sessions_fixture, TENANT, incident.id, expected_target_revision=expected,
    ) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert not steps and not calls and not manifests
    assert len(assessments) == 1 and assessments[0].reason == "TOOL_UNAVAILABLE"


@pytest.mark.asyncio
async def test_nonexistent_incident_cannot_reserve_or_publish_anything(sessions_fixture):
    missing = uuid4()
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, missing) == "ABSTAINED"
    async with sessions_fixture() as session:
        assert await session.scalar(select(DecisionAssessment).where(
            DecisionAssessment.incident_id == missing)) is None
        assert await session.scalar(select(ProbeCall).where(ProbeCall.incident_id == missing)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("message,reason", [
    ("operational target registration changed", "TARGET_CONFIG_CHANGED"),
    ("fixture probe budget denied", "TOOL_BLOCKED"),
])
async def test_initial_probe_denial_never_creates_causal_root(
    sessions_fixture, tmp_path, monkeypatch, message, reason,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch)

    async def deny(*args, **kwargs):
        raise ProbeDenied(message)

    monkeypatch.setattr(runtime, "invoke_operational_probe", deny)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(manifests) == 1 and not calls
    assert assessments[0].reason == reason
    assert steps[0].cause_scores == {} and steps[0].evidence_ids == []
    assert all(h["role"] == "INSUFFICIENT_EVIDENCE" for h in steps[0].competing_hypotheses)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["DENIED", "RESERVED", "CORRUPTED_REPLAY"])
async def test_replayed_denied_abandoned_and_corrupted_receipts_do_not_recollect(
    sessions_fixture, tmp_path, monkeypatch, outcome,
):
    incident, cfg = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D")
    if outcome == "CORRUPTED_REPLAY":
        collected = await gateway.invoke_operational_probe(
            sessions_fixture, TENANT, incident.id, 1, "ops.health", cfg,
        )
        async with sessions_fixture.begin() as session:
            ev = await session.get(Evidence, collected.evidence_id)
            ev.sha256 = "0"*64
    else:
        async with sessions_fixture.begin() as session:
            row = await session.get(Incident, incident.id)
            row.probe_used = 1
            session.add(ProbeCall(
                id=uuid4(), incident_id=incident.id, step_no=1, catalog_id="ops.health",
                outcome=outcome, evidence_id=None,
                created_at=datetime.now(UTC) - timedelta(minutes=2),
            ))

    async def no_collect(*args, **kwargs):
        pytest.fail("recorded terminal or expired reservation must never be collected again")

    monkeypatch.setattr(gateway, "_collect_operational_payload", no_collect)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(calls) == len(manifests) == 1
    assert assessments[0].reason == ("INSUFFICIENT_EVIDENCE" if outcome == "RESERVED" else "TOOL_BLOCKED")
    assert not steps[0].cause_scores
    assert all(h["role"] != "ROOT_CAUSE" and "recommendation" not in h
               for h in steps[0].competing_hypotheses)
    if outcome == "RESERVED":
        assert calls[0].outcome == "UNAVAILABLE" and calls[0].evidence_id is not None
        assert steps[0].evidence_ids == [str(calls[0].evidence_id)]
    else:
        assert steps[0].evidence_ids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("followup", [False, True])
async def test_cancellation_after_health_prevents_authoritative_publication(
    sessions_fixture, tmp_path, monkeypatch, followup,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D", logs=followup)
    real = runtime.invoke_operational_probe

    async def invoke(sessions, tenant, incident_id, step, catalog, target):
        result = await real(sessions, tenant, incident_id, step, catalog, target)
        if catalog == "ops.health":
            async with sessions_fixture() as session:
                row = await session.get(Incident, incident.id)
                version = row.status_version
            async with sessions_fixture() as session:
                await request_cancellation(session, TENANT, incident.id, version)
        return result

    monkeypatch.setattr(runtime, "invoke_operational_probe", invoke)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert not steps and not assessments and not manifests
    assert [c.catalog_id for c in calls] == ["ops.health"]


@pytest.mark.asyncio
async def test_fixed_runbook_stops_at_durable_budget_and_does_not_retrieve_memory(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch)
    original = gateway._collect_operational_payload
    monkeypatch.setattr(get_settings(), "max_probe_calls_per_incident", 3)

    async def collect(sessions, catalog, cfg, collected, timeout):
        if catalog == "ops.resources":
            return {"kind": "resource_queue_metrics", "status":"UNAVAILABLE",
                    "why": "NOT_CONFIGURED"}, "INVALID", collected
        return await original(sessions, catalog, cfg, collected, timeout)

    async def forbid_memory(*args, **kwargs):
        pytest.fail("fixed-runbook control must not retrieve experience memory")

    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    monkeypatch.setattr("backend.memory.lessons.retrieve_active_lessons", forbid_memory)
    assert await runtime.inspect_operational_incident(
        sessions_fixture, TENANT, incident.id, strategy="FIXED_RUNBOOK", allow_memory=True,
    ) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(assessments) == len(steps) == len(manifests) == 1
    assert [c.catalog_id for c in calls] == ["ops.health", "ops.logs", "ops.resources"]
    assert [c.outcome for c in calls] == ["OK", "OK", "UNAVAILABLE"]
    assert manifests[0].memory_mode == "NO_MEMORY_CONTROL" and manifests[0].lesson_ids == []
    assert steps[0].evidence_ids == [str(c.evidence_id) for c in calls]


@pytest.mark.asyncio
async def test_identical_existing_assessment_is_reused_not_changed(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, cfg = await _setup(sessions_fixture, tmp_path, monkeypatch, logs=False)
    collected = await gateway.invoke_operational_probe(
        sessions_fixture, TENANT, incident.id, 1, "ops.health", cfg,
    )
    digest = hashlib.sha256(json.dumps([str(collected.evidence_id)], separators=(",", ":")).encode()).hexdigest()
    prior = uuid4()
    async with sessions_fixture.begin() as session:
        session.add(DecisionAssessment(
            id=prior, tenant_id=TENANT, incident_id=incident.id, step_no=1,
            feature_version=runtime.CAUSAL_FEATURE_VERSION, threshold_version=runtime.CAUSAL_THRESHOLD_VERSION,
            evidence_digest=digest, risk_score=100, reason="TARGET_ALREADY_HEALTHY", outcome="ABSTAINED",
        ))
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(calls) == len(manifests) == 1
    assert assessments[0].id == prior and assessments[0].evidence_digest == digest
    assert steps[0].evidence_ids == [str(collected.evidence_id)]


@pytest.mark.asyncio
async def test_existing_lesson_revoked_during_probe_is_removed_from_context_manifest(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch, logs=False)
    now = datetime.now(UTC)
    async with sessions_fixture() as session:
        seed = await admit_incident(session, TENANT, "seed", IncidentCreate(target_id=TARGET))
    target_digest = hashlib.sha256(f"{TENANT}:{TARGET}".encode()).hexdigest()
    async with sessions_fixture.begin() as session:
        evidence_id, outcome_id, capsule_id, lesson_id = (uuid4() for _ in range(4))
        excerpt = '{"healthy":true}'
        session.add(Evidence(
            id=evidence_id, tenant_id=TENANT, incident_id=seed.id, target_id=TARGET,
            source="simulator.health", source_version="simulator-v1",
            observed_at=now-timedelta(minutes=1), captured_at=now-timedelta(minutes=1),
            expires_at=now+timedelta(days=7), sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
            redacted_excerpt=excerpt, classification="INTERNAL", validity="VALID",
        ))
        session.add(OutcomeRevision(
            id=outcome_id, tenant_id=TENANT, incident_id=seed.id, revision=1,
            label="VERIFIED", witness_source="SIMULATOR_WITNESS", observed_version=2, reason="verified",
        ))
        session.add(ExperienceConsent(incident_id=seed.id, tenant_id=TENANT, epoch=1, allowed=True, decided_at=now))
        await session.flush()
        session.add(ExperienceCapsule(
            id=capsule_id, tenant_id=TENANT, incident_id=seed.id, outcome_revision_id=outcome_id,
            consent_epoch=1, tenant_consent_epoch=0, target_digest=target_digest,
            evidence_ids=[str(evidence_id)], status="VALID", expires_at=now+timedelta(days=7),
        ))
        await session.flush()
        session.add(OperationalLesson(
            id=lesson_id, tenant_id=TENANT, source_capsule_id=capsule_id, source_outcome_id=outcome_id,
            target_digest=target_digest, rule_id="CHECK_VERSION",
            summary_redacted=LESSON_RULES["CHECK_VERSION"],
            target_family="simulator", policy_id="deterministic-v1", consent_epoch=1,
            status="ACTIVE", version=2, valid_from=now-timedelta(minutes=1), valid_until=now+timedelta(days=5),
        ))
    async with sessions_fixture() as session:
        assert [item.id for item in await retrieve_active_lessons(session,TENANT,TARGET,limit=4)] == [lesson_id]
    real = runtime.invoke_operational_probe

    async def invoke(*args, **kwargs):
        result = await real(*args, **kwargs)
        async with sessions_fixture.begin() as session:
            session.add(TenantExperienceConsent(
                tenant_id=TENANT, epoch=1, allowed=False, decided_at=datetime.now(UTC),
            ))
        return result

    monkeypatch.setattr(runtime, "invoke_operational_probe", invoke)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(calls) == len(manifests) == 1
    assert manifests[0].memory_mode == "NO_MEMORY" and manifests[0].lesson_ids == []
    assert assessments[0].reason == "TARGET_ALREADY_HEALTHY"


@pytest.mark.parametrize("mutate", [
    lambda p: p.pop("_m"),
    lambda p: p["_m"].update({"t":"wrong"}),
    lambda p: p["_m"].update({"o": 10**400}),
    lambda p: p["_m"].update({"o": 0}),
    lambda p: p.update({"services":[{}]}),
])
def test_corrupted_bound_metadata_or_modality_shape_retains_other_valid_rows(mutate):
    bad = _receipt("ops.health", {"services": {"api":{"s":"H","c":200}}})
    payload = json.loads(bad.redacted_excerpt)
    mutate(payload)
    bad.redacted_excerpt = json.dumps(payload, separators=(",", ":"))
    bad.sha256 = hashlib.sha256(bad.redacted_excerpt.encode()).hexdigest()
    good = _receipt("ops.health", {"services": {"api":{"s":"D","c":503}}}, observed=NOW, collected=NOW)
    records, corrupted = runtime._evidence_rows_to_records([bad,good], expected_revision=REV)
    assert [r.evidence_id for r in records] == [str(good.id)]
    assert corrupted == [str(bad.id)]
