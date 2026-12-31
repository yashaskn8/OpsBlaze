"""Runtime causal checks through local real gateway and SQLite persistence.

The collector boundary is deterministic; no remote targets or effect adapters.
"""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.investigator import runtime_causal as runtime
from backend.models import (
    ContextManifest,
    DecisionAssessment,
    EffectReceipt,
    Evidence,
    HypothesisStep,
    IncidentPlan,
    ProbeCall,
)
from backend.probes import operational_gateway as gateway
from backend.probes.gateway import ProbeDenied, ProbeResult
from backend.probes.operational_targets import (
    OperationalTargetConfig,
    clear_operational_target_cache,
    get_operational_target,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident

TENANT = "t-genesis2-scope"
TARGET = "service"
REV = "test-v2"
NOW = datetime(2026, 12, 19, tzinfo=UTC)


def _receipt(source, payload, *, observed=NOW, collected=NOW, validity="VALID",
             revision=REV, tenant=TENANT, target=TARGET, incident=None):
    text, ok = gateway._build_excerpt(
        {"kind": gateway.OPS_KIND[source], **payload},
        catalog_id=source, target_id=target, revision=revision,
        observed=observed, collected=collected, max_bytes=512,
    )
    assert ok
    return Evidence(
        id=uuid4(), tenant_id=tenant, incident_id=incident or uuid4(), target_id=target,
        source=source, source_version=gateway.OPS_SOURCE_VERSION,
        observed_at=observed, captured_at=collected, classification="INTERNAL",
        validity=validity, redacted_excerpt=text, sha256=hashlib.sha256(text.encode()).hexdigest(),
    )


async def _setup(sessions, tmp_path, monkeypatch, *, mode="H", logs=True):
    registry = tmp_path / "target.json"
    cfg = {
        "tenant_id": TENANT, "target_id": TARGET,
        "health_endpoints": {"api": "http://127.0.0.1:9/ready"},
    }
    if logs:
        cfg["logs_endpoint"] = "http://127.0.0.1:9/logs"
    registry.write_text(json.dumps({"targets": [cfg]}))
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(registry))
    clear_operational_target_cache()
    target = get_operational_target(TENANT, TARGET)
    assert target is not None

    async def collect(sessions, catalog_id, target, collected, timeout_ms):
        if catalog_id == "ops.health":
            return (
                {"kind": "service_health", "services": {"api": {
                    "s": mode, "c": 200 if mode == "H" else 503, "l": 1.0,
                }}},
                "VALID", collected,
            )
        if catalog_id == "ops.logs":
            return (
                {"kind": "application_logs", "service": "api", "total": 10,
                 "errors": 0, "ratio": 0.0, "cats": {}},
                "VALID", collected,
            )
        raise AssertionError(f"unexpected collector: {catalog_id}")

    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    async with sessions() as session:
        incident = await admit_incident(session, TENANT, "fixture", IncidentCreate(target_id=TARGET))
    return incident, target


async def _snapshot(sessions, incident):
    async with sessions() as session:
        steps = list(await session.scalars(select(HypothesisStep).where(
            HypothesisStep.incident_id == incident.id).order_by(HypothesisStep.step_no)))
        assessments = list(await session.scalars(select(DecisionAssessment).where(
            DecisionAssessment.incident_id == incident.id)))
        calls = list(await session.scalars(select(ProbeCall).where(
            ProbeCall.incident_id == incident.id).order_by(ProbeCall.step_no)))
        manifests = list(await session.scalars(select(ContextManifest).where(
            ContextManifest.incident_id == incident.id)))
        assert not list(await session.scalars(select(IncidentPlan).where(IncidentPlan.incident_id == incident.id)))
        assert not list(await session.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == incident.id)))
    return steps, assessments, calls, manifests


@pytest.mark.asyncio
async def test_unbound_same_incident_row_does_not_join_causal_evaluation(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, cfg = await _setup(sessions_fixture, tmp_path, monkeypatch, logs=False)
    real = runtime.invoke_operational_probe
    orphan_id = None

    async def invoke(*args, **kwargs):
        nonlocal orphan_id
        result = await real(*args, **kwargs)
        async with sessions_fixture.begin() as session:
            observed = await session.get(Evidence, result.evidence_id)
            # A structurally valid but independently unassociated persisted row.
            stamp = gateway.utc(observed.observed_at) + timedelta(milliseconds=1)
            orphan = _receipt(
                "ops.health", {"services": {"api": {"s": "D", "c": 503}}},
                observed=stamp, collected=stamp, revision=cfg.revision, incident=incident.id,
            )
            orphan_id = orphan.id
            session.add(orphan)
        return result

    monkeypatch.setattr(runtime, "invoke_operational_probe", invoke)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(calls) == len(manifests) == 1
    assert assessments[0].reason == "TARGET_ALREADY_HEALTHY"
    assert steps[0].competing_hypotheses == []
    assert steps[0].evidence_ids == manifests[0].evidence_ids == [str(calls[0].evidence_id)]
    assert str(orphan_id) not in steps[0].evidence_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong_return", ["id", "outcome", "excerpt"])
async def test_returned_receipt_must_match_exact_persisted_probe_call(
    sessions_fixture, tmp_path, monkeypatch, wrong_return,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D", logs=False)
    real = runtime.invoke_operational_probe

    async def invoke(*args, **kwargs):
        result = await real(*args, **kwargs)
        if wrong_return == "id":
            return replace(result, evidence_id=uuid4())
        if wrong_return == "outcome":
            return replace(result, outcome="UNAVAILABLE")
        return replace(result, excerpt='{"kind":"service_health","services":{"api":{"s":"H"}}}')

    monkeypatch.setattr(runtime, "invoke_operational_probe", invoke)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(calls) == len(manifests) == 1
    assert assessments[0].reason == "HASH_MISMATCH"
    assert steps[0].cause_scores == {}
    assert all(h["role"] == "INSUFFICIENT_EVIDENCE" and "recommendation" not in h
               for h in steps[0].competing_hypotheses)
    assert steps[0].evidence_ids == manifests[0].evidence_ids
    assert set(steps[0].evidence_ids) <= {str(calls[0].evidence_id)}


@pytest.mark.asyncio
@pytest.mark.parametrize("block", ["denied", "corrupt", "changed"])
async def test_invalidated_final_assessment_does_not_publish_supported_causal_claim(
    sessions_fixture, tmp_path, monkeypatch, block,
):
    incident, cfg = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D")
    real = runtime.invoke_operational_probe
    trace = []

    async def invoke(sessions, tenant, incident_id, step, catalog, target):
        trace.append(catalog)
        if catalog == "ops.logs" and block == "denied":
            raise ProbeDenied("fixture capability denied")
        result = await real(sessions, tenant, incident_id, step, catalog, target)
        if catalog == "ops.logs" and block == "corrupt":
            async with sessions_fixture.begin() as session:
                row = await session.get(Evidence, result.evidence_id)
                row.sha256 = "0" * 64
        return result

    initial_registry = runtime.get_operational_target

    def target(tenant, target_id):
        if block == "changed" and trace:
            return replace(cfg, revision="new-revision")
        return initial_registry(tenant, target_id)

    monkeypatch.setattr(runtime, "invoke_operational_probe", invoke)
    monkeypatch.setattr(runtime, "get_operational_target", target)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, _, _ = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == 1
    assert assessments[0].reason == {
        "denied": "TOOL_BLOCKED", "corrupt": "HASH_MISMATCH", "changed": "TARGET_CONFIG_CHANGED",
    }[block]
    assert steps[0].cause_scores == {}
    assert steps[0].competing_hypotheses
    assert all(h["role"] == h["status"] == "INSUFFICIENT_EVIDENCE"
               and "recommendation" not in h
               for h in steps[0].competing_hypotheses)


@pytest.mark.asyncio
async def test_existing_inconsistent_assessment_cannot_attest_new_hypothesis(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D", logs=False)
    existing_id = uuid4()
    async with sessions_fixture.begin() as session:
        session.add(DecisionAssessment(
            id=existing_id, tenant_id=TENANT, incident_id=incident.id, step_no=1,
            feature_version=runtime.CAUSAL_FEATURE_VERSION,
            threshold_version=runtime.CAUSAL_THRESHOLD_VERSION,
            evidence_digest="0"*64, risk_score=100, reason="INSUFFICIENT_EVIDENCE",
            outcome="ABSTAINED",
        ))
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert not steps and not manifests
    assert len(assessments) == 1 and assessments[0].id == existing_id
    assert assessments[0].reason == "INSUFFICIENT_EVIDENCE"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_terminal_hypothesis_published_during_collection_prevents_second_publication(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch, logs=False)
    real = runtime.invoke_operational_probe
    prior_id = uuid4()

    async def invoke(*args, **kwargs):
        result = await real(*args, **kwargs)
        async with sessions_fixture.begin() as session:
            session.add(HypothesisStep(
                id=prior_id, incident_id=incident.id, step_no=9,
                model_id=runtime.CAUSAL_MODEL_ID, prompt_version="causal-v1",
                evidence_ids=[], cause_scores={}, probe_id="ops.health",
                decision="ABSTAINED_INSUFFICIENT_EVIDENCE",
            ))
        return result

    monkeypatch.setattr(runtime, "invoke_operational_probe", invoke)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == 1 and steps[0].id == prior_id
    assert not assessments and not manifests and len(calls) == 1


@pytest.mark.asyncio
async def test_exact_replayed_probe_receipt_retains_support_without_recollection(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, cfg = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D", logs=False)
    first = await gateway.invoke_operational_probe(sessions_fixture, TENANT, incident.id, 1, "ops.health", cfg)

    async def no_collect(*args, **kwargs):
        pytest.fail("completed immutable observation must not be recollected")

    monkeypatch.setattr(gateway, "_collect_operational_payload", no_collect)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(calls) == len(manifests) == 1
    assert assessments[0].reason == "READ_ONLY_RECOMMENDATION"
    assert steps[0].competing_hypotheses
    assert any(h["role"] == "ROOT_CAUSE" for h in steps[0].competing_hypotheses)
    assert all(not h["recommendation"]["auto_execute"] for h in steps[0].competing_hypotheses
               if "recommendation" in h)
    assert steps[0].evidence_ids == manifests[0].evidence_ids == [str(first.evidence_id)]


@pytest.mark.parametrize("source,payload", [
    ("ops.config", {"service": "api", "changed": True, "mismatch": False}),
    ("ops.resources", {"service": "api", "sat": False, "cpu": 0.1}),
    ("ops.logs", {"service": "api", "total": 1, "errors": 0, "ratio": 0.0, "cats": {}}),
])
def test_modality_timestamp_after_collection_never_enters_causal_observation(source, payload):
    row = _receipt(source, payload, observed=NOW + timedelta(seconds=1), collected=NOW)
    records, corrupted = runtime._evidence_rows_to_records([row], expected_revision=REV)
    assert records == [] and corrupted == [str(row.id)]


@pytest.mark.parametrize("source,payload", [
    ("ops.logs", {"service": "api", "total": 2, "errors": "invalid", "ratio": 0.0}),
    ("ops.logs", {"service": "api", "total": 2, "errors": 3, "ratio": 1.0, "cats": {}}),
    ("ops.resources", {"service": "api", "sat": True, "cpu": True}),
    ("ops.postgres", {"service": "pg", "ok": True, "lw": -1, "ug": 0, "mw": 0.0, "cu": 0.2}),
])
def test_malformed_measurements_are_isolated_from_independent_valid_evidence(source, payload):
    bad = _receipt(source, payload)
    good = _receipt("ops.health", {"services": {"api": {"s": "H", "c": 200}}})
    records, corrupted = runtime._evidence_rows_to_records([bad, good], expected_revision=REV)
    assert [r.evidence_id for r in records] == [str(good.id)]
    assert corrupted == [str(bad.id)]


def test_no_measurement_does_not_invent_healthy_counter_values():
    rows = [
        _receipt("ops.logs", {"service": "api"}),
        _receipt("ops.resources", {"service": "api", "sat": False}),
        _receipt("ops.postgres", {"service": "pg", "ok": True}),
    ]
    records, rejected = runtime._evidence_rows_to_records(rows, expected_revision=REV)
    assert not rejected
    assert [r.evidence_id for r in records] == [str(r.id) for r in rows]
    assert all(r.availability == "UNAVAILABLE" for r in records)


def test_adaptive_queue_hints_only_reorder_registered_interfaces():
    config = OperationalTargetConfig(
        tenant_id=TENANT, target_id=TARGET, service_archetype="fixture",
        health_endpoints={}, dependencies=(("api","pg"),),
        revision=REV, config_endpoint="http://127.0.0.1:9/config",
        resources_endpoint="http://127.0.0.1:9/resources",
        logs_endpoint="http://127.0.0.1:9/logs",
    )
    health = json.dumps({"services": {"api": {"e": "config mismatch and queue overload", "s": "X"}}})
    # Genesis VIII intentionally moved un-self-reported resource/log/dependency
    # probes ahead of health-hinted ops.config (commit 34138ad); hints still
    # only reorder registered interfaces and malformed JSON falls back safely.
    assert runtime._select_adaptive_queue(health, config, ["PROBE_HEALTH_FIRST"]) == [
        "ops.resources", "ops.dependencies", "ops.config", "ops.logs",
    ]
    assert runtime._select_adaptive_queue("bad json", config, ["PROBE_HEALTH_FIRST"]) == [
        "ops.dependencies", "ops.config", "ops.resources", "ops.logs",
    ]
    assert runtime._select_adaptive_queue('{"services":{"invalid":5}}', config, []) == [
        "ops.dependencies", "ops.config", "ops.resources", "ops.logs",
    ]


@pytest.mark.parametrize("result", [
    None, ProbeResult("OK", uuid4(), "{}"), ProbeResult("UNAVAILABLE", None, "{}"),
    ProbeResult("UNAVAILABLE", uuid4(), "bad json"),
    ProbeResult("UNAVAILABLE", uuid4(), "[]"),
    ProbeResult("UNAVAILABLE", uuid4(), '{"kind":"service_health","status":"UNAVAILABLE","why":"AUTHORITY_REVOKED"}'),
])
def test_only_bound_explicit_timeout_marker_qualifies_for_followup(result):
    assert not runtime._health_collection_timed_out(result)


@pytest.mark.asyncio
async def test_same_revision_changed_registry_snapshot_blocks_final_claim(
    sessions_fixture, tmp_path, monkeypatch,
):
    incident, cfg = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D", logs=False)
    original_lookup = runtime.get_operational_target
    calls = 0

    def lookup(tenant, target):
        nonlocal calls
        calls += 1
        if calls == 1:
            return original_lookup(tenant, target)
        # Deliberately same version string, semantically different authorized registry.
        return replace(cfg, health_endpoints={"api": "http://127.0.0.1:9/new-ready"})

    monkeypatch.setattr(runtime, "get_operational_target", lookup)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, _, _ = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == 1
    assert assessments[0].reason == "TARGET_CONFIG_CHANGED"
    assert steps[0].cause_scores == {}
    assert all(h["status"] == "INSUFFICIENT_EVIDENCE" for h in steps[0].competing_hypotheses)


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["foreign_health", "missing_health", "foreign_logs", "foreign_edge"])
async def test_digest_bound_compact_receipt_still_requires_complete_registered_producer_scope(
    sessions_fixture, tmp_path, monkeypatch, variant,
):
    incident, _ = await _setup(sessions_fixture, tmp_path, monkeypatch, mode="D",
                               logs=variant == "foreign_logs")
    config_file = tmp_path / "target.json"
    config = json.loads(config_file.read_text())
    target = config["targets"][0]
    if variant == "missing_health":
        target["health_endpoints"]["peer"] = "http://127.0.0.1:9/peer"
    if variant == "foreign_edge":
        target["services"] = ["db"]
        target["dependencies"] = [["api", "db"]]
    config_file.write_text(json.dumps(config))
    clear_operational_target_cache()

    async def collect(sessions, catalog, cfg, collected, timeout_ms):
        if catalog == "ops.health":
            service = "foreign" if variant == "foreign_health" else "api"
            status = "H" if variant == "missing_health" else "D"
            payload = {"kind": "service_health", "services": {
                service: {"s": status, "c": 200 if status == "H" else 503, "l": 1.0},
            }}
        elif catalog == "ops.logs":
            payload = {"kind": "application_logs", "service": "foreign", "total": 20,
                       "errors": 20, "cats": {"application_error": 20}, "ratio": 1.0}
        elif catalog == "ops.dependencies":
            payload = {"kind": "service_dependencies", "prov": "registry", "edges": [["api","foreign"]]}
        else:
            raise AssertionError(f"unexpected collector: {catalog}")
        return payload, "VALID", collected

    monkeypatch.setattr(gateway, "_collect_operational_payload", collect)
    assert await runtime.inspect_operational_incident(sessions_fixture, TENANT, incident.id) == "ABSTAINED"
    steps, assessments, calls, manifests = await _snapshot(sessions_fixture, incident)
    assert len(steps) == len(assessments) == len(manifests) == 1
    assert assessments[0].reason == "HASH_MISMATCH"
    assert steps[0].cause_scores == {}
    assert all(h["status"] == "INSUFFICIENT_EVIDENCE" and "recommendation" not in h
               for h in steps[0].competing_hypotheses)
    # The actual persisted receipt remains auditable, but cannot attest a claim.
    assert steps[0].evidence_ids == manifests[0].evidence_ids == [str(c.evidence_id) for c in calls]
