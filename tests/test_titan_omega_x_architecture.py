"""TITAN OMEGA X end-to-end architecture, Defect A-J remediation, 20-component lifecycle,
isolated response failure-mode, verified learning, and HTTP API tests.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient

from backend.agentic_contracts import (
    ALL_ANALYTICAL_AGENT_CONTRACTS,
    CONTROLLED_EXECUTOR_CONTRACT,
    HandoffReplayGuard,
    sign_authenticated_handoff,
    verify_authenticated_handoff,
)
from backend.agentic_defense import (
    AgenticDefenseControlPlane,
    sign_policy_version,
)
from backend.api import app
from backend.collaborative_intelligence import run_independent_verification
from backend.controlled_response import (
    ControlledDefensiveResponseExecutor,
    IsolatedContainmentSandbox,
    ResponseAuthorizationError,
    ResponsePreconditionError,
    sign_response_authorization,
    verify_recovery_and_outcomes,
)
from backend.security_infra_data import (
    RepoLensEvidenceBundle,
    RepoLensFinding,
    compute_repolens_bundle_digest,
)
from backend.security_ingest import BackpressureError, SecurityEventV2
from backend.settings import Settings, get_settings
from backend.verified_learning import (
    AdjudicatedOutcomeSample,
    LearningGovernanceError,
    adjudication_statement,
    train_and_publish_verified_model,
    validate_training_corpus,
)


def _until() -> datetime:
    return datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)


def test_defect_a_b_g_h_real_execution_accounting_threat_intel_freshness_and_policy() -> None:
    """Proves Defects A, B, G, H are genuinely resolved."""
    until = _until()
    obs = until - timedelta(seconds=30)
    tenant = "tenant-ox-1"
    ev = SecurityEventV2(
        version=2, tenant=tenant, source="net-1", event_id="ev-1",
        asset="api-gateway", kind="network", observed=obs,
        action="ddos_signal", outcome="failure", peer="ext-1", bytes_sent=5_000_000, connections=1000,
    )

    # Defect G: absent freshness_report MUST yield UNKNOWN (never fresh!)
    plane = AgenticDefenseControlPlane()
    res_no_fresh = plane.investigate_omega_x(tenant=tenant, events=[ev], until=until, freshness_report=None)
    assert res_no_fresh["telemetry_integrity"]["freshness_status"] == "UNKNOWN"
    assert res_no_fresh["telemetry_integrity"]["all_fresh"] is False
    assert res_no_fresh["telemetry_integrity"]["freshness_unknown"] is True
    assert res_no_fresh["abstention"]["uncertainty_level"] == "elevated"

    # Defect A + B: ALL 19 analytical agents actually executed & tracked; Threat Intel executed independently!
    assert len(ALL_ANALYTICAL_AGENT_CONTRACTS) == 19
    assert CONTROLLED_EXECUTOR_CONTRACT.component_number == 19
    assert res_no_fresh["agents_invoked"] == 19
    assert res_no_fresh["execution_accounting"]["actually_executed_count"] == 19
    assert "threat_intelligence" in res_no_fresh["execution_accounting"]["actually_executed_agents"]
    assert "threat_intelligence" in res_no_fresh["agent_outputs"]
    assert res_no_fresh["effect_authorized"] is False
    assert res_no_fresh["promotion_eligible"] is False

    # Defect A + H: restricting signed policy to a subset of roles skips disallowed agents honestly!
    priv = Ed25519PrivateKey.generate()
    restricted_roles = (
        "telemetry_integrity",
        "threat_intelligence",
        "network_intelligence",
        "alert_triage",
        "response_recommendation",
        "independent_verification",
    )
    policy = sign_policy_version(
        policy_id="restricted-ox-policy",
        version=1,
        allowed_agent_roles=restricted_roles,
        max_delegation_depth=4,
        private_key=priv,
    )
    res_pol = plane.investigate_omega_x(
        tenant=tenant, events=[ev], until=until,
        freshness_report={"checked": True, "missing_or_stale_sources": []},
        policy=policy, policy_public_key=priv.public_key(),
    )
    assert res_pol["agents_invoked"] == len(restricted_roles)
    assert res_pol["execution_accounting"]["status_counts"]["skipped"] == 19 - len(restricted_roles)
    assert res_pol["execution_accounting"]["per_agent"]["endpoint_intelligence"]["status"] == "skipped"
    assert res_pol["execution_accounting"]["per_agent"]["endpoint_intelligence"]["reason"] == "denied_by_signed_policy"


def test_defect_d_failure_isolation_and_defect_e_authenticated_handoffs() -> None:
    """Proves bounded concurrent failure isolation (Defect D) and signed replay-protected handoffs (Defect E)."""
    until = _until()
    obs = until - timedelta(seconds=20)
    tenant = "tenant-ox-de"
    ev = SecurityEventV2(
        version=2, tenant=tenant, source="edr-1", event_id="ep-iso-1",
        asset="app-node-1", kind="endpoint", observed=obs,
        action="file_integrity", outcome="failure", severity=9,
    )
    plane = AgenticDefenseControlPlane()
    res = plane.investigate_omega_x(
        tenant=tenant, events=[ev], until=until,
        freshness_report={"checked": True, "missing_or_stale_sources": []},
        fault_inject_agent="endpoint_intelligence",
    )
    assert res["execution_accounting"]["per_agent"]["endpoint_intelligence"]["status"] == "failed"
    assert res["execution_accounting"]["per_agent"]["network_intelligence"]["status"] in ("completed", "abstained")
    assert res["concurrency_telemetry"]["max_workers"] >= 2

    # Defect E: Ed25519 signed handoff verification + tamper + expiry + replay protection
    hk = Ed25519PrivateKey.generate()
    guard = HandoffReplayGuard()
    payload = {"asset": "app-node-1", "signal": "file_integrity"}
    env = sign_authenticated_handoff(
        tenant=tenant, investigation_id="inv-e-1",
        sender_agent="alert_triage", recipient_agent="rca_investigation",
        payload=payload, evidence_refs=("event:edr-1:ep-iso-1",),
        visited_agents=("telemetry_integrity", "alert_triage"),
        signing_key=hk, now=until, ttl_seconds=60,
    )
    ok, reason = verify_authenticated_handoff(
        env, expected_tenant=tenant, expected_investigation_id="inv-e-1",
        expected_recipient="rca_investigation", payload=payload,
        verify_key=hk.public_key(), replay_guard=guard, now=until + timedelta(seconds=5),
    )
    assert ok is True and reason == "verified"

    # Replaying same nonce fails closed
    ok_rep, r_rep = verify_authenticated_handoff(
        env, expected_tenant=tenant, expected_investigation_id="inv-e-1",
        expected_recipient="rca_investigation", payload=payload,
        verify_key=hk.public_key(), replay_guard=guard, now=until + timedelta(seconds=6),
    )
    assert ok_rep is False and r_rep == "replayed_handoff_nonce"

    # Tampered payload fails closed
    ok_tamp, r_tamp = verify_authenticated_handoff(
        env, expected_tenant=tenant, expected_investigation_id="inv-e-1",
        expected_recipient="rca_investigation", payload={"asset": "tampered"},
        verify_key=hk.public_key(), now=until + timedelta(seconds=5),
    )
    assert ok_tamp is False and r_tamp == "payload_digest_mismatch"

    # Expired handoff fails closed
    ok_exp, r_exp = verify_authenticated_handoff(
        env, expected_tenant=tenant, expected_investigation_id="inv-e-1",
        expected_recipient="rca_investigation", payload=payload,
        verify_key=hk.public_key(), now=until + timedelta(seconds=120),
    )
    assert ok_exp is False and r_exp == "handoff_expired_or_future"


def test_defect_f_independent_verification_rejects_fabricated_citations() -> None:
    """Proves Defect F: Independent Verification resolves citations and can REJECT an investigation."""
    hk = Ed25519PrivateKey.generate()
    guard = HandoffReplayGuard()
    env = sign_authenticated_handoff(
        tenant="t-f", investigation_id="inv-f",
        sender_agent="response_recommendation", recipient_agent="independent_verification",
        payload={"ok": True}, evidence_refs=("event:src:real-1",),
        visited_agents=("alert_triage", "response_recommendation"),
        signing_key=hk,
    )
    ver, out = run_independent_verification(
        tenant="t-f",
        investigation_id="inv-f",
        authoritative_evidence_refs={"event:src:real-1"},
        agent_outputs={},
        recommendations=[{
            "recommendation_id": "rec-fake-1",
            "action_type": "endpoint_isolation_review",
            "target_asset": "node-9",
            "evidence_citations": ["event:fabricated:does-not-exist"],
            "requires_independent_approval": True,
            "effect_authorized": False,
        }],
        handoffs=[(env, {"ok": True})],
        handoff_verify_key=hk.public_key(),
        replay_guard=guard,
        adversarial_report={"challenges": [], "recommendation_safety_concerns": []},
        audit_chain_valid=True,
    )
    assert ver["verdict"] == "REJECTED"
    assert ver["investigation_rejected"] is True
    assert len(ver["invalid_citations"]) == 1
    assert out.execution_status == "completed"


def test_defect_i_windowed_streaming_and_backpressure_and_repolens_optional_interface() -> None:
    """Proves Defect I bounded windowed streaming + backpressure & optional RepoLens bundle."""
    until = _until()
    obs = until - timedelta(seconds=30)
    tenant = "tenant-stream"
    events = [
        SecurityEventV2(
            version=2, tenant=tenant, source="prom-1", event_id=f"s-ev-{i}",
            asset="api-gateway", kind="metric", observed=obs,
            action="recovery", outcome="success", latency_ms=25.0,
        )
        for i in range(60)
    ]
    plane = AgenticDefenseControlPlane()
    stream_res = plane.investigate_stream_windows(
        tenant=tenant, events=events, until=until, window_size=25, max_total_queued=100,
        freshness_report={"checked": True, "missing_or_stale_sources": []},
    )
    assert stream_res["windows_processed"] == 3
    assert stream_res["total_events_processed"] == 60
    assert stream_res["effect_authorized"] is False

    with pytest.raises(BackpressureError):
        plane.investigate_stream_windows(
            tenant=tenant, events=events, until=until, window_size=25, max_total_queued=50,
        )

    # Optional RepoLens verified bundle + tampered rejection
    finding = RepoLensFinding(
        finding_id="rl-01", asset="api-gateway", category="vulnerable_dependency",
        severity="high", package="urllib3", advisory_id="CVE-2026-5555", evidence_ref="src/client.py:12",
    )
    raw_b = {
        "schema_version": "repolens-evidence-v1",
        "tenant": tenant, "repo_id": "opsblaze-demo", "commit_sha": "a" * 40,
        "generated_at": until.isoformat(), "findings": [finding.model_dump(mode="json")],
    }
    valid_bundle = RepoLensEvidenceBundle(
        tenant=tenant, repo_id="opsblaze-demo", commit_sha="a" * 40,
        generated_at=until, findings=(finding,), bundle_sha256=compute_repolens_bundle_digest(raw_b),
    )
    res_rl = plane.investigate_omega_x(
        tenant=tenant, events=events[:2], until=until, repolens_bundle=valid_bundle,
        freshness_report={"checked": True, "missing_or_stale_sources": []},
    )
    assert res_rl["exposure_management"]["repolens_integration"]["status"] == "verified"
    assert res_rl["exposure_management"]["repolens_integration"]["findings_imported"] == 1


def test_component_19_and_agent_20_full_lifecycle_and_all_12_failure_modes() -> None:
    """Tests Component 19 isolated executor + Agent 20 independent verifier across all Section 13 failure modes."""
    until = _until()
    tenant = "bank-sandbox-tenant"
    sandbox = IsolatedContainmentSandbox()
    sandbox.register_target(tenant=tenant, target_asset="api-gateway", owner="sec-ops-team", healthy=True, version=1)
    executor = ControlledDefensiveResponseExecutor(sandbox=sandbox)
    auth_key = Ed25519PrivateKey.generate()

    # 1. Analytical agent self-authorization forbidden
    with pytest.raises(ResponseAuthorizationError):
        sign_response_authorization(
            tenant=tenant, investigation_id="inv-1", recommendation_id="rec-1",
            action_type="apply_sandbox_rate_limit", target_asset="api-gateway",
            target_owner="sec-ops-team", approved_scope="asset:api-gateway",
            authorizer_id="agent:response_recommendation", private_key=auth_key, now=until,
        )

    # 2. Expired authorization rejected
    expired_grant = sign_response_authorization(
        tenant=tenant, investigation_id="inv-1", recommendation_id="rec-1",
        action_type="apply_sandbox_rate_limit", target_asset="api-gateway",
        target_owner="sec-ops-team", approved_scope="asset:api-gateway",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until - timedelta(minutes=10), ttl_seconds=60,
    )
    with pytest.raises(ResponseAuthorizationError, match="expired"):
        executor.execute_authorized_action(
            grant=expired_grant, authorizer_public_key=auth_key.public_key(),
            idempotency_key="idem-exp", expected_version=1, fence=1, now=until,
        )

    # 3. Revoked authorization rejected
    rev_grant = sign_response_authorization(
        tenant=tenant, investigation_id="inv-1", recommendation_id="rec-2",
        action_type="apply_sandbox_rate_limit", target_asset="api-gateway",
        target_owner="sec-ops-team", approved_scope="asset:api-gateway",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until,
    )
    executor.revoke_grant(rev_grant.grant_id)
    with pytest.raises(ResponseAuthorizationError, match="revoked"):
        executor.execute_authorized_action(
            grant=rev_grant, authorizer_public_key=auth_key.public_key(),
            idempotency_key="idem-rev", expected_version=1, fence=1, now=until,
        )

    # 4. Incorrect target / wrong owner rejected
    bad_owner_grant = sign_response_authorization(
        tenant=tenant, investigation_id="inv-1", recommendation_id="rec-3",
        action_type="apply_sandbox_rate_limit", target_asset="api-gateway",
        target_owner="wrong-owner", approved_scope="asset:api-gateway",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until,
    )
    with pytest.raises(ResponsePreconditionError, match="owner"):
        executor.execute_authorized_action(
            grant=bad_owner_grant, authorizer_public_key=auth_key.public_key(),
            idempotency_key="idem-owner", expected_version=1, fence=1, now=until,
        )

    # 5. Emergency suspension blocks execution fail-closed
    good_grant = sign_response_authorization(
        tenant=tenant, investigation_id="inv-1", recommendation_id="rec-4",
        action_type="apply_sandbox_rate_limit", target_asset="api-gateway",
        target_owner="sec-ops-team", approved_scope="asset:api-gateway",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until,
    )
    executor.suspend(tenant=tenant)
    with pytest.raises(ResponsePreconditionError, match="emergency_suspension"):
        executor.execute_authorized_action(
            grant=good_grant, authorizer_public_key=auth_key.public_key(),
            idempotency_key="idem-good", expected_version=1, fence=1, now=until,
        )
    executor.resume(tenant=tenant)

    for key, version, fence in (("", 1, 1), ("invalid\nkey", 1, 1), ("idem-good", True, 1), ("idem-good", 1, True)):
        with pytest.raises(ResponsePreconditionError, match="invalid_operation_identity"):
            executor.execute_authorized_action(
                grant=good_grant, authorizer_public_key=auth_key.public_key(),
                idempotency_key=key, expected_version=version, fence=fence, now=until,
            )

    # 6. Authorized execution + idempotent duplicate replay + independent Agent 20 verification + rollback
    receipt = executor.execute_authorized_action(
        grant=good_grant, authorizer_public_key=auth_key.public_key(),
        idempotency_key="idem-good", expected_version=1, fence=1, now=until,
    )
    assert receipt.state == "CONFIRMED"
    replay_receipt = executor.execute_authorized_action(
        grant=good_grant, authorizer_public_key=auth_key.public_key(),
        idempotency_key="idem-good", expected_version=1, fence=1, now=until,
    )
    assert replay_receipt.effect_id == receipt.effect_id

    ver, _ = verify_recovery_and_outcomes(tenant=tenant, investigation_id="inv-1", sandbox=sandbox, receipt=receipt)
    assert ver["lifecycle_stage"] == "INDEPENDENTLY_VERIFIED"
    assert ver["incident_closure_eligible"] is True

    # Rollback + independent rollback verification
    rb = executor.execute_rollback(tenant=tenant, effect_id=receipt.effect_id, now=until + timedelta(seconds=10))
    assert rb.state == "ROLLED_BACK"
    ver_rb, _ = verify_recovery_and_outcomes(tenant=tenant, investigation_id="inv-1", sandbox=sandbox, receipt=rb)
    assert ver_rb["lifecycle_stage"] == "ROLLBACK_VERIFIED"
    assert ver_rb["rollback_verified"] is True

    # 7. Lost acknowledgment -> UNKNOWN -> Agent 20 reconciles independently!
    sandbox.register_target(tenant=tenant, target_asset="edge-2", owner="sec-ops-team", healthy=True, version=1)
    g_lost = sign_response_authorization(
        tenant=tenant, investigation_id="inv-2", recommendation_id="rec-lost",
        action_type="apply_sandbox_rate_limit", target_asset="edge-2",
        target_owner="sec-ops-team", approved_scope="asset:edge-2",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until,
    )
    r_lost = executor.execute_authorized_action(
        grant=g_lost, authorizer_public_key=auth_key.public_key(),
        idempotency_key="idem-lost", expected_version=1, fence=1, now=until, inject_fault="lost_ack",
    )
    assert r_lost.state == "UNKNOWN"
    v_lost, _ = verify_recovery_and_outcomes(tenant=tenant, investigation_id="inv-2", sandbox=sandbox, receipt=r_lost)
    assert v_lost["lifecycle_stage"] == "INDEPENDENTLY_VERIFIED"

    # 8. Partial completion -> Agent 20 denies closure -> rollback recovers!
    sandbox.register_target(tenant=tenant, target_asset="edge-3", owner="sec-ops-team", healthy=True, version=1)
    g_part = sign_response_authorization(
        tenant=tenant, investigation_id="inv-3", recommendation_id="rec-part",
        action_type="quarantine_sandbox_endpoint", target_asset="edge-3",
        target_owner="sec-ops-team", approved_scope="asset:edge-3",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until,
    )
    r_part = executor.execute_authorized_action(
        grant=g_part, authorizer_public_key=auth_key.public_key(),
        idempotency_key="idem-part", expected_version=1, fence=1, now=until, inject_fault="partial_completion",
    )
    assert r_part.state == "PARTIAL_COMPLETION"
    v_part, _ = verify_recovery_and_outcomes(tenant=tenant, investigation_id="inv-3", sandbox=sandbox, receipt=r_part)
    assert v_part["incident_closure_eligible"] is False
    assert v_part["lifecycle_stage"] == "RECOVERY_FAILED"

    # 9. Uncertain timeout -> OUTCOME_UNKNOWN, closure denied
    sandbox.register_target(tenant=tenant, target_asset="edge-4", owner="sec-ops-team", healthy=True, version=1)
    g_to = sign_response_authorization(
        tenant=tenant, investigation_id="inv-4", recommendation_id="rec-to",
        action_type="enable_sandbox_circuit_breaker", target_asset="edge-4",
        target_owner="sec-ops-team", approved_scope="asset:edge-4",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until,
    )
    r_to = executor.execute_authorized_action(
        grant=g_to, authorizer_public_key=auth_key.public_key(),
        idempotency_key="idem-to", expected_version=1, fence=1, now=until, inject_fault="uncertain_timeout",
    )
    v_to, _ = verify_recovery_and_outcomes(tenant=tenant, investigation_id="inv-4", sandbox=sandbox, receipt=r_to)
    assert v_to["lifecycle_stage"] == "OUTCOME_UNKNOWN"
    assert v_to["incident_closure_eligible"] is False

    # 10. Postcondition failure & rollback recovery failure
    sandbox.register_target(tenant=tenant, target_asset="edge-5", owner="sec-ops-team", healthy=True, version=1)
    g_pc = sign_response_authorization(
        tenant=tenant, investigation_id="inv-5", recommendation_id="rec-pc",
        action_type="isolate_sandbox_session", target_asset="edge-5",
        target_owner="sec-ops-team", approved_scope="asset:edge-5",
        authorizer_id="human-reviewer-1", private_key=auth_key, now=until,
    )
    r_pc = executor.execute_authorized_action(
        grant=g_pc, authorizer_public_key=auth_key.public_key(),
        idempotency_key="idem-pc", expected_version=1, fence=1, now=until, inject_fault="postcondition_unhealthy",
    )
    v_pc, _ = verify_recovery_and_outcomes(tenant=tenant, investigation_id="inv-5", sandbox=sandbox, receipt=r_pc)
    assert v_pc["lifecycle_stage"] == "CLOSURE_DENIED"
    rb_fail = executor.execute_rollback(tenant=tenant, effect_id=r_pc.effect_id, inject_recovery_failure=True)
    assert rb_fail.state == "NEEDS_REVIEW"
    v_rbf, _ = verify_recovery_and_outcomes(tenant=tenant, investigation_id="inv-5", sandbox=sandbox, receipt=rb_fail)
    assert v_rbf["lifecycle_stage"] == "RECOVERY_FAILED"


def test_verified_local_learning_rejects_unverified_contaminated_and_publishes_dual_signed(tmp_path: Path) -> None:
    """Section 14: Verified local learning with contamination & negative-transfer protection."""
    tenant = "tenant-learn"
    auth_k = Ed25519PrivateKey.generate()
    pub_k = Ed25519PrivateKey.generate()

    def _mk(i: int, y: int, *, verified: bool = True, quarantined: bool = False, by: str = "human-analyst") -> AdjudicatedOutcomeSample:
        feats = {
            "failures": 6.0 if y else 0.5,
            "denials": 5.0 if y else 0.2,
            "connections": 4.0 if y else 1.0,
            "bytes_sent": 5.0 if y else 0.5,
            "latency_ms": 2.0 if y else 0.5,
            "loss_ratio": 0.4 if y else 0.0,
        }
        return AdjudicatedOutcomeSample(
            sample_id=f"samp-{i}", tenant=tenant, features=feats, label=y,
            adjudicated_by=by, outcome_verified=verified, quarantined=quarantined,
            outcome_provenance_sha256=f"{i + 1:064x}",
        )

    train = [_mk(i, i % 2) for i in range(20)]
    val = [_mk(100 + i, i % 2) for i in range(12)]

    # Unverified sample rejected fail-closed
    bad_train = list(train)
    bad_train[0] = _mk(0, 1, verified=False)
    with pytest.raises(LearningGovernanceError, match="unverified"):
        train_and_publish_verified_model(
            directory=tmp_path / "m_bad", tenant=tenant, revision=1, generation=1,
            train_samples=bad_train, val_samples=val, protected_holdout_ids={"hold-1"},
            authority_key=auth_k, publisher_key=pub_k, custodian="ml-sec-owner", now=1_800_000_000,
        )

    # Holdout contamination rejected fail-closed
    with pytest.raises(LearningGovernanceError, match="contamination"):
        train_and_publish_verified_model(
            directory=tmp_path / "m_contam", tenant=tenant, revision=1, generation=1,
            train_samples=train, val_samples=val, protected_holdout_ids={"samp-3"},
            authority_key=auth_k, publisher_key=pub_k, custodian="ml-sec-owner", now=1_800_000_000,
        )

    # A new sample ID does not make a previously used verified outcome independent.
    from dataclasses import replace

    overlapping = [replace(val[0], outcome_provenance_sha256=train[0].outcome_provenance_sha256), *val[1:]]
    with pytest.raises(LearningGovernanceError, match="outcome_contamination"):
        train_and_publish_verified_model(
            directory=tmp_path / "m_overlap", tenant=tenant, revision=1, generation=1,
            train_samples=train, val_samples=overlapping, protected_holdout_ids=set(),
            authority_key=auth_k, publisher_key=pub_k, custodian="ml-sec-owner", now=1_800_000_000,
        )
    assert not (tmp_path / "m_overlap").exists()

    reviewer = Ed25519PrivateKey.generate()
    split = adjudication_statement(*[
        validate_training_corpus(rows, tenant=tenant, protected_holdout_ids=set())[1]
        for rows in (train, val)
    ])
    for signer, message, reason in (
        (auth_k, split, "independent_adjudication"),
        (reviewer, split + b"wrong", "adjudication_mismatch"),
    ):
        with pytest.raises(LearningGovernanceError, match=reason):
            train_and_publish_verified_model(
                directory=tmp_path / "rejected", tenant=tenant, revision=1, generation=1,
                train_samples=train, val_samples=val, protected_holdout_ids=set(),
                authority_key=auth_k, publisher_key=pub_k, custodian="ml-sec-owner", now=1_800_000_000,
                adjudicator_pin=signer.public_key(), adjudication_signature=signer.sign(message),
            )
    assert not (tmp_path / "rejected").exists()

    # Clean adjudicated corpus publishes dual-signed non-executable shadow release with promotion_eligible=False
    res = train_and_publish_verified_model(
        directory=tmp_path / "m_good", tenant=tenant, revision=1, generation=1,
        train_samples=train, val_samples=val, protected_holdout_ids={"hold-999"},
        authority_key=auth_k, publisher_key=pub_k, custodian="ml-sec-owner", now=1_800_000_000,
        baseline_val_f1=0.70,
        adjudicator_pin=reviewer.public_key(), adjudication_signature=reviewer.sign(split),
    )
    assert res["published"] is True
    assert res["promotion_eligible"] is False
    assert res["effect_authorized"] is False
    assert res["val_metrics"]["f1"] >= 0.9
    assert res["baseline_val_f1"] == 0.6667
    assert res["comparison"]["baseline_metrics"]["fp"] == 6


@pytest.mark.asyncio
async def test_omega_x_http_routes_auth_and_end_to_end() -> None:
    op_token = "ox-op-token-123"
    rev_token = "ox-rev-token-456"
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        local_token=op_token,
        review_token=rev_token,
        environment="development",
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://oxtest") as client:
            # Unauthenticated rejected
            assert (await client.get("/v1/security/omega-x/agents")).status_code in (401, 403, 422)
            op_h = {"X-OpsBlaze-Token": op_token, "X-Tenant-Id": "bank-sandbox-tenant"}
            rev_h = {
                "X-OpsBlaze-Token": op_token,
                "X-OpsBlaze-Reviewer-Token": rev_token,
                "X-Tenant-Id": "bank-sandbox-tenant",
            }

            r_reg = await client.get("/v1/security/omega-x/agents", headers=op_h)
            assert r_reg.status_code == 200
            reg = r_reg.json()
            assert reg["total_runtime_responsibilities"] == 20
            assert reg["analytical_agent_count"] == 19
            assert reg["isolated_executor_component"]["real_world_effect_authorized"] is False

            r_stat = await client.get("/v1/security/omega-x/status", headers=op_h)
            assert r_stat.status_code == 200
            assert r_stat.json()["real_world_effect_authorized"] is False

            r_inv = await client.post(
                "/v1/security/omega-x/investigate",
                headers=op_h,
                json={
                    "as_of": "2026-12-26T12:00:00Z",
                    "freshness_report": {"checked": True, "missing_or_stale_sources": []},
                    "events": [{
                        "version": 2, "tenant": "bank-sandbox-tenant", "source": "edr-1",
                        "event_id": "ox-http-1", "asset": "settlement-bus", "kind": "endpoint",
                        "observed": "2026-12-26T11:59:30Z", "action": "file_integrity",
                        "outcome": "failure", "severity": 9,
                    }],
                },
            )
            assert r_inv.status_code == 200
            body = r_inv.json()
            assert body["agents_invoked"] == 19
            assert body["effect_authorized"] is False

            # Operator cannot execute reviewer-gated sandbox response (403); independent reviewer succeeds!
            resp_payload = {
                "investigation_id": body["investigation_id"],
                "recommendation_id": "rec-sandbox-1",
                "action_type": "apply_sandbox_rate_limit",
                "target_asset": "api-gateway",
                "target_owner": "sec-ops",
                "approved_scope": "asset:api-gateway",
                "idempotency_key": "http-sandbox-idem-1",
                "rollback_after_verify": True,
            }
            assert (await client.post("/v1/security/omega-x/sandbox-response", headers=op_h, json=resp_payload)).status_code == 403
            r_sb = await client.post("/v1/security/omega-x/sandbox-response", headers=rev_h, json=resp_payload)
            assert r_sb.status_code == 200
            sb = r_sb.json()
            assert sb["real_world_effect_authorized"] is False
            assert sb["recovery_verification"]["lifecycle_stage"] == "INDEPENDENTLY_VERIFIED"
            assert sb["rollback_verification"]["rollback_verified"] is True
    finally:
        app.dependency_overrides.clear()
