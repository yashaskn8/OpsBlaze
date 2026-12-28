"""Admitted inventory does not authorize effects or authenticate a self-hashed advisory."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.agentic_contracts import AgentOutput, HandoffReplayGuard
from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.collaborative_intelligence import run_independent_verification
from backend.security_infra_data import analyze_exposure_posture
from backend.supply_chain_intel import (
    CloudConfigObservation,
    ServiceAccountRecord,
    SoftwareComponent,
    artifact_digest_pin,
    compute_advisory_digest,
    exposure_source_ref,
    validate_untrusted_advisory,
)

TENANT = "exposure-qualification"
NOW = datetime(2026, 12, 22, tzinfo=UTC)
ASSET = "updater-service"
INV = "inv-exposure-proof"


@pytest.fixture
def inventory():
    # Same joined dependency/advisory pattern as test_agentic_defense_and_supply_chain.
    raw = {"advisory_id": "CVE-2026-12345", "source_feed": "cisa_kev", "ecosystem": "pypi",
               "package": "demo-updater", "affected_versions": ["1.2.0"], "fixed_version": "1.2.1",
               "severity_score": 9.1, "known_exploited": True,
               "published_at": (NOW - timedelta(days=1)).isoformat()}
    raw["source_digest"] = compute_advisory_digest(raw)
    component = SoftwareComponent(tenant=TENANT, asset=ASSET, ecosystem="pypi", package="demo-updater",
                                  version="1.2.0", artifact_sha256="a" * 64, deployed_at=NOW)
    return component, validate_untrusted_advisory(raw), raw


def _run(**inputs):
    return AgenticDefenseControlPlane().investigate_omega_x(
        tenant=TENANT, investigation_id=INV, events=[], until=NOW,
        freshness_report={"checked": True},
        budget=ExecutionBudget(max_steps=64, max_concurrency=1, deadline_seconds=120),
        **inputs,
    )


def _verify(obs, refs, records, *, remediated=()):
    source_map = {exposure_source_ref(record): record for record in records}
    result, _ = run_independent_verification(
        tenant=TENANT, investigation_id=INV, authoritative_evidence_refs=set(source_map),
        authoritative_exposure_sources=source_map, authoritative_remediated_keys=set(remediated),
        agent_outputs={"exposure_management": AgentOutput(
            agent_id="exposure_management", investigation_id=INV, tenant=TENANT,
            observations=(obs,), confidence=0.8, execution_status="completed", audit_id="audit-exposure-test",
            recommended_next_step="review evidence", duration_ms=1.0,
        )},
        recommendations=[{"recommendation_id": "rec-exposure-test", "action_type": "patch_prioritization_review",
                              "target_asset": ASSET, "evidence_citations": refs, "effect_authorized": False,
                              "requires_independent_approval": True}],
        handoffs=[], handoff_verify_key=b"", replay_guard=HandoffReplayGuard(),
        adversarial_report={}, audit_chain_valid=True,
    )
    assert result["effect_authorized"] is False
    return not result["investigation_rejected"]


def test_full_investigation_preserves_real_typed_exposure_and_shared_source_provenance(inventory):
    component, advisory, _ = inventory
    result = _run(components=[component], advisories=[advisory])
    expected = {exposure_source_ref(component), exposure_source_ref(advisory)}
    match, = result["threat_intelligence"]["matched_threats"]
    finding, = result["exposure_management"]["findings"]
    recommendation, = [r for r in result["recommendations"] if r["action_type"] == "patch_prioritization_review"]
    assert set(match["citations"]) == set(finding["citations"]) == set(recommendation["evidence_citations"]) == expected
    assert not result["independent_verification"]["investigation_rejected"]
    assert expected.issubset(result["agent_outputs"]["independent_verification"]["input_evidence_refs"])
    assert result["effect_authorized"] is False and recommendation["effect_authorized"] is False


@pytest.mark.parametrize("fault", ["none", "derived_only", "missing_advisory", "wrong_affected_version", "wrong_asset", "already_remediated"])
def test_independent_verifier_rederives_the_exposure_from_complete_bound_inputs(inventory, fault):
    component, advisory, _ = inventory
    report, _ = analyze_exposure_posture(tenant=TENANT, investigation_id=INV, components=[component], advisories=[advisory])
    obs, = report["findings"]
    records = [component, advisory]
    refs = tuple(obs["citations"])
    remediated = ()
    if fault == "derived_only":
        refs = tuple(obs["evidence"])
    elif fault == "missing_advisory":
        refs = (exposure_source_ref(component),)
        obs = {**obs, "citations": refs}
    elif fault in ("wrong_affected_version", "wrong_asset"):
        if fault == "wrong_affected_version":
            advisory = advisory.model_copy(update={"affected_versions": ("9.0",)})
        else:
            component = component.model_copy(update={"asset": "unrelated-asset"})
        records = [component, advisory]
        refs = tuple(exposure_source_ref(record) for record in records)
        obs = {**obs, "citations": refs}
    elif fault == "already_remediated":
        remediated = ((ASSET, advisory.advisory_id),)
    assert _verify(obs, refs, records, remediated=remediated) is (fault == "none")


def test_other_real_exposure_categories_remain_verifiable(inventory):
    component, _, _ = inventory
    expected = {("pypi", "demo-updater", "1.2.0"): "b" * 64}
    account = ServiceAccountRecord(tenant=TENANT, asset=ASSET, principal_hash="acct", role_scope="admin", mfa_enforced=False, key_age_days=4)
    config = CloudConfigObservation(tenant=TENANT, asset=ASSET, provider="aws", resource_type="store", wildcard_iam_policy=True, observed_at=NOW)
    report, _ = analyze_exposure_posture(tenant=TENANT, investigation_id=INV, components=[component], expected_digests=expected, service_accounts=[account], cloud_configs=[config])
    records = [component, artifact_digest_pin(component, expected), account, config]
    assert len(report["findings"]) == 3
    for finding in report["findings"]:
        assert _verify(finding, tuple(finding["citations"]), records)


@pytest.mark.parametrize("missing", ["advisory", "component"])
def test_missing_vulnerability_counterpart_is_not_a_negative_match(inventory, missing):
    component, advisory, _ = inventory
    result = _run(**({"components": [component]} if missing == "advisory" else {"advisories": [advisory]}))
    threat = result["agent_outputs"]["threat_intelligence"]
    assert threat["execution_status"] == "abstained" and threat["confidence"] == 0
    assert threat["missing_information"] and not result["threat_intelligence"]["matched_threats"]


def test_raw_self_digest_advisory_stays_an_unverified_hint(inventory):
    component, _, raw = inventory
    result = _run(components=[component], raw_untrusted_advisories=[raw])
    match, = result["threat_intelligence"]["matched_threats"]
    assert match["advisory_support"] == "raw_schema_and_self_digest_only"
    assert all(not r.startswith("unverified:") for r in result["agent_outputs"]["independent_verification"]["input_evidence_refs"])
    assert not any(r["action_type"] == "patch_prioritization_review" for r in result["recommendations"])
    assert result["agent_outputs"]["threat_intelligence"]["confidence"] <= 0.45
