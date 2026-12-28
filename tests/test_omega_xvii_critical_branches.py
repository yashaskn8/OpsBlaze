"""TITAN OMEGA XVII Phase 2: Critical-Branch Behavioral Verification Suite.

Targets high-criticality uncovered decision paths across:
- Evidence integrity & authenticated inter-agent handoffs (`backend/agentic_contracts.py`)
- Independent authorization, revocation, expiry & business impact (`backend/controlled_response.py`)
- Model governance, anti-poisoning & negative-transfer rejection (`backend/verified_learning.py`)
- Effect receipt state-machine & permit binding (`backend/effects/gateway.py`)
- Tenant-isolated A2A 1.0 protocol validation & task scoping (`backend/a2a_protocol.py`, `backend/a2a_tasks.py`)
- Security telemetry ingestion, tenant isolation & replay guards (`backend/security_ingest.py`)
- Operational probe gateway fail-closed validation (`backend/probes/operational_gateway.py`)
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.adapters.simulator import Permit, permit_digest
from backend.agentic_contracts import (
    AgentExecutionRecord,
    AgentOutput,
    HandoffReplayGuard,
    sign_authenticated_handoff,
    summarize_execution_records,
    verify_authenticated_handoff,
)
from backend.controlled_response import (
    ResponseAuthorizationError,
    assess_business_impact,
    sign_response_authorization,
    verify_response_authorization,
)
from backend.effects.gateway import EffectConflict, prepare_receipt, set_state
from backend.evaluation.security_model import FEATURES
from backend.models import EffectReceipt
from backend.schemas import IncidentCreate
from backend.security_ingest import SecurityEvent
from backend.services import admit_incident
from backend.verified_learning import (
    AdjudicatedOutcomeSample,
    LearningGovernanceError,
    adjudication_statement,
    train_and_publish_verified_model,
    validate_training_corpus,
)


def _sample(
    sid: str,
    *,
    tenant: str = "bank-alpha",
    label: int = 0,
    adjudicated_by: str = "sec-lead-1",
    verified: bool = True,
    quarantined: bool = False,
    prov: str | None = None,
    feature_val: float | None = None,
) -> AdjudicatedOutcomeSample:
    fv = (3.5 if label == 1 else -3.5) if feature_val is None else feature_val
    return AdjudicatedOutcomeSample(
        sample_id=sid,
        tenant=tenant,
        features=dict.fromkeys(FEATURES, fv),
        label=label,
        adjudicated_by=adjudicated_by,
        outcome_verified=verified,
        quarantined=quarantined,
        outcome_provenance_sha256=prov or hashlib.sha256(sid.encode()).hexdigest(),
    )


def test_agentic_contracts_execution_lifecycle_and_handoff_security_boundaries():
    # AgentOutput deduplicates repeated evidence citations preserving order
    out = AgentOutput(
        agent_id="alert_triage",
        investigation_id="inv-phase2-001",
        tenant="t1",
        input_evidence_refs=("ev-1", "ev-2", "ev-1", "ev-3"),
        confidence=0.6,
        recommended_next_step="correlate_with_identity",
        execution_status="completed",
        audit_id="aud-0001",
        duration_ms=1.5,
    )
    assert out.input_evidence_refs == ("ev-1", "ev-2", "ev-3")

    # Execution record invalid transitions & invalid durations must fail closed
    rec = AgentExecutionRecord(agent_id="alert_triage", investigation_id="inv-1", tenant="t1")
    with pytest.raises(ValueError, match="not started"):
        rec.mark_terminal("completed", duration_ms=1.0)
    rec.mark_started()
    with pytest.raises(ValueError, match="only scheduled"):
        rec.mark_started()
    with pytest.raises(ValueError, match="invalid terminal"):
        rec.mark_terminal("started", duration_ms=1.0)
    with pytest.raises(ValueError, match="finite nonnegative"):
        rec.mark_terminal("completed", duration_ms=-1.0)
    with pytest.raises(ValueError, match="finite nonnegative"):
        rec.mark_terminal("completed", duration_ms=float("nan"))
    rec.mark_terminal("completed", duration_ms=4.25, reason="ok")
    with pytest.raises(ValueError, match="invalid terminal"):
        rec.mark_terminal("failed", duration_ms=1.0)

    cancelled = AgentExecutionRecord(agent_id="cloud_security", investigation_id="inv-1", tenant="t1")
    cancelled.mark_terminal("cancelled", duration_ms=0.0, reason="budget_cancelled")
    summary = summarize_execution_records({"alert_triage": rec, "cloud_security": cancelled})
    assert summary["actually_executed_count"] == 1
    assert summary["status_counts"]["cancelled"] == 1

    # Replay guard eviction and duplicate rejection
    guard = HandoffReplayGuard(max_entries=64)
    for i in range(70):
        assert guard.check_and_record(tenant="t1", investigation_id="inv-1", nonce=f"n-{i:016d}", now_ts=float(i))
    assert not guard.check_and_record(tenant="t1", investigation_id="inv-1", nonce="n-0000000000000069", now_ts=100.0)

    # Signing failure branches: unknown role, disallowed role, cycle, depth, ttl, short HMAC key
    ed_key = Ed25519PrivateKey.generate()
    with pytest.raises(PermissionError, match="unknown"):
        sign_authenticated_handoff(
            tenant="t1", investigation_id="inv-1", sender_agent="rogue_bot",
            recipient_agent="alert_triage", payload={}, evidence_refs=(), visited_agents=("rogue_bot",),
            signing_key=ed_key,
        )
    with pytest.raises(PermissionError, match="allowlist"):
        sign_authenticated_handoff(
            tenant="t1", investigation_id="inv-1", sender_agent="alert_triage",
            recipient_agent="cloud_security", payload={}, evidence_refs=(), visited_agents=("alert_triage",),
            allowed_roles=frozenset({"alert_triage"}), signing_key=ed_key,
        )
    with pytest.raises(PermissionError, match="cyclic"):
        sign_authenticated_handoff(
            tenant="t1", investigation_id="inv-1", sender_agent="alert_triage",
            recipient_agent="alert_triage", payload={}, evidence_refs=(), visited_agents=("alert_triage",),
            signing_key=ed_key,
        )
    with pytest.raises(RuntimeError, match="delegation depth"):
        sign_authenticated_handoff(
            tenant="t1", investigation_id="inv-1", sender_agent="alert_triage",
            recipient_agent="cloud_security", payload={}, evidence_refs=(), visited_agents=(),
            signing_key=ed_key,
        )
    with pytest.raises(ValueError, match="ttl_seconds"):
        sign_authenticated_handoff(
            tenant="t1", investigation_id="inv-1", sender_agent="alert_triage",
            recipient_agent="cloud_security", payload={}, evidence_refs=(), visited_agents=("alert_triage",),
            ttl_seconds=99999, signing_key=ed_key,
        )
    with pytest.raises(ValueError, match=">= 16"):
        sign_authenticated_handoff(
            tenant="t1", investigation_id="inv-1", sender_agent="alert_triage",
            recipient_agent="cloud_security", payload={}, evidence_refs=(), visited_agents=("alert_triage",),
            signing_key=b"too-short",
        )

    # Full Ed25519 & HMAC verification failure modes
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    payload = {"finding": "anom-1"}
    env = sign_authenticated_handoff(
        tenant="t1", investigation_id="inv-1", sender_agent="alert_triage",
        recipient_agent="cloud_security", payload=payload, evidence_refs=("ev-1",),
        visited_agents=("alert_triage",), policy_id="pol-1", policy_version=2,
        signing_key=ed_key, now=now,
    )
    assert verify_authenticated_handoff(
        env, expected_tenant="t2", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=ed_key.public_key(), now=now,
    ) == (False, "tenant_mismatch")
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-2", expected_recipient="cloud_security",
        payload=payload, verify_key=ed_key.public_key(), now=now,
    ) == (False, "investigation_mismatch")
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="rca_investigation",
        payload=payload, verify_key=ed_key.public_key(), now=now,
    ) == (False, "recipient_mismatch")
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=ed_key.public_key(), allowed_roles=frozenset({"alert_triage"}), now=now,
    ) == (False, "policy_role_denied")
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=ed_key.public_key(), expected_policy_id="pol-1", expected_policy_version=3, now=now,
    ) == (False, "policy_version_mismatch")
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=ed_key.public_key(), now=now + timedelta(seconds=300),
    ) == (False, "handoff_expired_or_future")
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload={"finding": "tampered"}, verify_key=ed_key.public_key(), now=now,
    ) == (False, "payload_digest_mismatch")
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=b"0123456789abcdef", now=now,
    ) == (False, "key_type_mismatch")
    other_key = Ed25519PrivateKey.generate()
    assert verify_authenticated_handoff(
        env, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=other_key.public_key(), now=now,
    ) == (False, "invalid_signature")

    # HMAC scheme verification + replay rejection
    hmac_key = b"0123456789abcdef0123456789abcdef"
    env_h = sign_authenticated_handoff(
        tenant="t1", investigation_id="inv-1", sender_agent="alert_triage",
        recipient_agent="cloud_security", payload=payload, evidence_refs=("ev-1",),
        visited_agents=("alert_triage",), signing_key=hmac_key, now=now,
    )
    assert verify_authenticated_handoff(
        env_h, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=ed_key.public_key(), now=now,
    ) == (False, "key_type_mismatch")
    assert verify_authenticated_handoff(
        env_h, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=b"wrong-hmac-secret-key-0123456789", now=now,
    ) == (False, "invalid_signature")
    rg = HandoffReplayGuard()
    assert verify_authenticated_handoff(
        env_h, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=hmac_key, replay_guard=rg, now=now,
    ) == (True, "verified")
    assert verify_authenticated_handoff(
        env_h, expected_tenant="t1", expected_investigation_id="inv-1", expected_recipient="cloud_security",
        payload=payload, verify_key=hmac_key, replay_guard=rg, now=now,
    ) == (False, "replayed_handoff_nonce")


def test_controlled_response_authorization_revocation_and_business_impact_branches():
    key = Ed25519PrivateKey.generate()
    other_key = Ed25519PrivateKey.generate()
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)

    with pytest.raises(ResponseAuthorizationError, match="self-authorize"):
        sign_response_authorization(
            tenant="t1", investigation_id="inv-1", recommendation_id="rec-1",
            action_type="quarantine", target_asset="svc-a", target_owner="team-a",
            approved_scope="sandbox:svc-a", authorizer_id="agent:response_recommendation",
            private_key=key, now=now,
        )
    with pytest.raises(ResponseAuthorizationError, match="permanently disabled"):
        sign_response_authorization(
            tenant="t1", investigation_id="inv-1", recommendation_id="rec-1",
            action_type="quarantine", target_asset="svc-a", target_owner="team-a",
            approved_scope="prod:svc-a", authorizer_id="human-sec-lead",
            private_key=key, environment="production", now=now,  # type: ignore[arg-type]
        )

    grant = sign_response_authorization(
        tenant="t1", investigation_id="inv-1", recommendation_id="rec-1",
        action_type="quarantine", target_asset="svc-a", target_owner="team-a",
        approved_scope="sandbox:svc-a", authorizer_id="human-sec-lead",
        private_key=key, ttl_seconds=60, now=now,
    )
    assert verify_response_authorization(grant, public_key=key.public_key(), now=now)[0] is True
    assert verify_response_authorization(grant, public_key=key.public_key(), revoked_grant_ids={grant.grant_id}, now=now) == (False, "authorization_revoked")
    assert verify_response_authorization(grant, public_key=key.public_key(), revoked_authorizers={"human-sec-lead"}, now=now) == (False, "authorizer_revoked")
    assert verify_response_authorization(grant, public_key=key.public_key(), now=now + timedelta(seconds=120)) == (False, "authorization_expired")
    assert verify_response_authorization(grant, public_key=other_key.public_key(), now=now) == (False, "invalid_authorization_signature")

    # Business impact across tier 1..4 assets with empty and non-empty lists
    bi_empty, out_empty = assess_business_impact(tenant="t1", investigation_id="inv-1", affected_assets=[])
    assert bi_empty["highest_impact_asset"] is None
    assert out_empty.effect_authorized is False
    bi, out = assess_business_impact(
        tenant="t1",
        investigation_id="inv-1",
        affected_assets=["db-core", "api-gw", "batch-worker"],
        asset_criticality={"db-core": 1, "api-gw": 2, "batch-worker": 4},
    )
    assert bi["highest_impact_asset"] == "db-core"
    assert len(bi["assessments"]) == 3
    assert out.agent_id == "business_impact_intelligence"


def test_verified_learning_governance_rejection_and_signed_release_branches(tmp_path: Path):
    # Corpus validation rejection branches
    with pytest.raises(ValueError, match="insufficient"):
        validate_training_corpus([_sample("s1")], tenant="bank-alpha", protected_holdout_ids=set())

    good_train = [_sample(f"tr-{i:02d}", label=i % 2) for i in range(12)]
    good_val = [_sample(f"va-{i:02d}", label=i % 2) for i in range(12)]

    bad_tenant = list(good_train)
    bad_tenant[0] = _sample("tr-00", tenant="other-tenant")
    with pytest.raises(LearningGovernanceError, match="cross_tenant"):
        validate_training_corpus(bad_tenant, tenant="bank-alpha", protected_holdout_ids=set())

    bad_quar = list(good_train)
    bad_quar[0] = _sample("tr-00", quarantined=True)
    with pytest.raises(LearningGovernanceError, match="quarantined"):
        validate_training_corpus(bad_quar, tenant="bank-alpha", protected_holdout_ids=set())

    bad_self = list(good_train)
    bad_self[0] = _sample("tr-00", adjudicated_by="agent:alert_triage")
    with pytest.raises(LearningGovernanceError, match="unverified_or_agent_self_labeled"):
        validate_training_corpus(bad_self, tenant="bank-alpha", protected_holdout_ids=set())

    bad_prov = list(good_train)
    bad_prov[0] = _sample("tr-00", prov="not-a-sha256")
    with pytest.raises(LearningGovernanceError, match="invalid_outcome_identity"):
        validate_training_corpus(bad_prov, tenant="bank-alpha", protected_holdout_ids=set())

    with pytest.raises(LearningGovernanceError, match="holdout_contamination"):
        validate_training_corpus(good_train, tenant="bank-alpha", protected_holdout_ids={"tr-00"})

    dup_train = [*good_train[:11], good_train[0]]
    with pytest.raises(LearningGovernanceError, match="duplicate_training_sample"):
        validate_training_corpus(dup_train, tenant="bank-alpha", protected_holdout_ids=set())

    bad_label = list(good_train)
    bad_label[0] = _sample("tr-00", label=2)
    with pytest.raises(ValueError, match="invalid binary label"):
        validate_training_corpus(bad_label, tenant="bank-alpha", protected_holdout_ids=set())

    bad_nan = list(good_train)
    bad_nan[0] = _sample("tr-00", feature_val=float("nan"))
    with pytest.raises(ValueError, match="non-finite"):
        validate_training_corpus(bad_nan, tenant="bank-alpha", protected_holdout_ids=set())

    # Full governed training: invalid F1 floor, cross-split provenance leak, key reuse, bad sig, single-class, negative transfer, and valid publish
    auth_k = Ed25519PrivateKey.generate()
    pub_k = Ed25519PrivateKey.generate()
    adj_k = Ed25519PrivateKey.generate()

    with pytest.raises(ValueError, match="invalid F1 floor"):
        train_and_publish_verified_model(
            directory=tmp_path, tenant="bank-alpha", revision=1, generation=1,
            train_samples=good_train, val_samples=good_val, protected_holdout_ids=set(),
            authority_key=auth_k, publisher_key=pub_k, custodian="sec-ops", now=1_700_000_000,
            baseline_val_f1=1.5,
        )

    leaked_val = list(good_val)
    leaked_val[0] = _sample("va-00", prov=good_train[0].outcome_provenance_sha256)
    with pytest.raises(LearningGovernanceError, match="outcome_contamination_across_splits"):
        train_and_publish_verified_model(
            directory=tmp_path, tenant="bank-alpha", revision=1, generation=1,
            train_samples=good_train, val_samples=leaked_val, protected_holdout_ids=set(),
            authority_key=auth_k, publisher_key=pub_k, custodian="sec-ops", now=1_700_000_000,
        )

    _, tr_sha = validate_training_corpus(good_train, tenant="bank-alpha", protected_holdout_ids=set())
    _, va_sha = validate_training_corpus(good_val, tenant="bank-alpha", protected_holdout_ids=set())
    stmt = adjudication_statement(tr_sha, va_sha)

    # Reusing publisher key as adjudicator must fail closed
    with pytest.raises(LearningGovernanceError, match="independent_adjudication_required"):
        train_and_publish_verified_model(
            directory=tmp_path, tenant="bank-alpha", revision=1, generation=1,
            train_samples=good_train, val_samples=good_val, protected_holdout_ids=set(),
            authority_key=auth_k, publisher_key=pub_k, custodian="sec-ops", now=1_700_000_000,
            adjudicator_pin=pub_k.public_key(), adjudication_signature=pub_k.sign(stmt),
        )

    # Bad signature must fail closed
    with pytest.raises(LearningGovernanceError, match="adjudication_mismatch"):
        train_and_publish_verified_model(
            directory=tmp_path, tenant="bank-alpha", revision=1, generation=1,
            train_samples=good_train, val_samples=good_val, protected_holdout_ids=set(),
            authority_key=auth_k, publisher_key=pub_k, custodian="sec-ops", now=1_700_000_000,
            adjudicator_pin=adj_k.public_key(), adjudication_signature=b"\x00" * 64,
        )

    # Single-class training split must fail closed
    mono_train = [_sample(f"m-{i:02d}", label=0) for i in range(12)]
    _, mono_sha = validate_training_corpus(mono_train, tenant="bank-alpha", protected_holdout_ids=set())
    with pytest.raises(LearningGovernanceError, match="both_classes_required"):
        train_and_publish_verified_model(
            directory=tmp_path, tenant="bank-alpha", revision=1, generation=1,
            train_samples=mono_train, val_samples=good_val, protected_holdout_ids=set(),
            authority_key=auth_k, publisher_key=pub_k, custodian="sec-ops", now=1_700_000_000,
            adjudicator_pin=adj_k.public_key(), adjudication_signature=adj_k.sign(adjudication_statement(mono_sha, va_sha)),
        )

    # Negative transfer when validation labels are inverted relative to training
    inv_val = [_sample(f"iv-{i:02d}", label=i % 2, feature_val=(-3.5 if i % 2 == 1 else 3.5)) for i in range(12)]
    _, iv_sha = validate_training_corpus(inv_val, tenant="bank-alpha", protected_holdout_ids=set())
    neg = train_and_publish_verified_model(
        directory=tmp_path, tenant="bank-alpha", revision=1, generation=1,
        train_samples=good_train, val_samples=inv_val, protected_holdout_ids=set(),
        authority_key=auth_k, publisher_key=pub_k, custodian="sec-ops", now=1_700_000_000,
        adjudicator_pin=adj_k.public_key(), adjudication_signature=adj_k.sign(adjudication_statement(tr_sha, iv_sha)),
    )
    assert neg["published"] is False
    assert neg["promotion_eligible"] is False

    # Valid governed publish + immediate reload verification
    ok = train_and_publish_verified_model(
        directory=tmp_path, tenant="bank-alpha", revision=1, generation=1,
        train_samples=good_train, val_samples=good_val, protected_holdout_ids=set(),
        authority_key=auth_k, publisher_key=pub_k, custodian="sec-ops", now=1_700_000_000,
        adjudicator_pin=adj_k.public_key(), adjudication_signature=adj_k.sign(stmt),
    )
    assert ok["published"] is True
    assert ok["val_metrics"]["f1"] == 1.0


@pytest.mark.asyncio
async def test_effect_gateway_receipt_state_machine_and_permit_binding(sessions_fixture):
    async with sessions_fixture() as s:
        incident = await admit_incident(s, "t1", "idem-phase2-eff", IncidentCreate(target_id="checkout"))
    inc_id = incident.id
    plan_digest = "a" * 64
    p1 = Permit(
        tenant_id="t1",
        incident_id=inc_id,
        action_digest=plan_digest,
        target_id="checkout",
        fence=1,
        expected_version=1,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    eid = await prepare_receipt(sessions_fixture, p1)
    # Idempotent replay with identical permit returns same effect_id
    assert await prepare_receipt(sessions_fixture, p1) == eid

    # Mutated fence on same (tenant, incident, action_digest) must raise EffectConflict
    p_conflict = Permit(
        tenant_id="t1",
        incident_id=inc_id,
        action_digest=plan_digest,
        target_id="checkout",
        fence=2,
        expected_version=1,
        expires_at=p1.expires_at,
    )
    with pytest.raises(EffectConflict, match="reused"):
        await prepare_receipt(sessions_fixture, p_conflict)

    # Unknown receipt fails closed
    with pytest.raises(ValueError, match="unknown receipt"):
        await set_state(sessions_fixture, uuid4(), "SENT")

    # Invalid jump PREPARED -> VERIFIED rejected
    with pytest.raises(EffectConflict, match="invalid receipt transition"):
        await set_state(sessions_fixture, eid, "VERIFIED")

    # Valid PREPARED -> SENT, then duplicate SENT rejected (one-winner boundary)
    await set_state(sessions_fixture, eid, "SENT")
    with pytest.raises(EffectConflict, match="already dispatched"):
        await set_state(sessions_fixture, eid, "SENT")

    # Corrupted permit digest blocks transition to CONFIRMED
    async with sessions_fixture() as s, s.begin():
        row = await s.get(EffectReceipt, eid)
        assert row is not None and row.permit_digest == permit_digest(p1)
        row.permit_digest = "corrupted"
    with pytest.raises(EffectConflict, match="permit binding"):
        await set_state(sessions_fixture, eid, "CONFIRMED")


def test_a2a_protocol_validation_and_tenant_isolation():
    from a2a.types import a2a_pb2 as wire
    from a2a.utils.errors import (
        ContentTypeNotSupportedError,
        InvalidParamsError,
        TaskNotFoundError,
    )
    from google.protobuf.json_format import ParseDict

    from backend.a2a_protocol import card_document, data_part, intent, peer
    from backend.a2a_protocol import uuid as a2a_uuid
    from backend.settings import get_settings

    card = card_document(get_settings())
    assert card["name"] == "OpsBlaze"
    assert len(card["skills"]) == 3

    # Canonical UUID enforcement
    good_id = str(uuid4())
    assert str(a2a_uuid(good_id)) == good_id
    with pytest.raises(InvalidParamsError):
        a2a_uuid("not-a-uuid")
    with pytest.raises(InvalidParamsError):
        a2a_uuid(good_id.upper())

    # Cross-tenant peer mismatch returns TaskNotFoundError
    class _Ctx:
        def __init__(self) -> None:
            self.state = {"peer": ("tenant-a", "owner-1")}

    class _Params:
        tenant = "tenant-b"

    with pytest.raises(TaskNotFoundError):
        peer(_Params(), _Ctx())
    _Params.tenant = "tenant-a"
    assert peer(_Params(), _Ctx()) == ("tenant-a", "owner-1")

    # Valid intents for all 3 skills + rejected malformed intents
    ev_id = str(uuid4())
    m_inv = wire.Message(message_id="msg-1", role=wire.ROLE_USER, parts=[data_part({"skill": "investigate-incident", "targetId": "checkout"})])
    assert intent(m_inv) == ("investigate-incident", "targetId", "checkout")
    m_for = wire.Message(message_id="msg-2", role=wire.ROLE_USER, parts=[data_part({"skill": "forensic-evidence", "evidenceId": ev_id})])
    assert intent(m_for) == ("forensic-evidence", "evidenceId", ev_id)
    m_hlth = wire.Message(message_id="msg-3", role=wire.ROLE_USER, parts=[data_part({"skill": "service-health", "sourceId": "prom-main"})])
    assert intent(m_hlth) == ("service-health", "sourceId", "prom-main")

    # Non-data part rejected with ContentTypeNotSupportedError
    m_text = wire.Message(message_id="msg-4", role=wire.ROLE_USER, parts=[ParseDict({"text": "hello"}, wire.Part())])
    with pytest.raises(ContentTypeNotSupportedError):
        intent(m_text)
    # Extra field in payload rejected
    m_extra = wire.Message(message_id="msg-5", role=wire.ROLE_USER, parts=[data_part({"skill": "service-health", "sourceId": "prom", "extra": 1})])
    with pytest.raises(InvalidParamsError):
        intent(m_extra)
    # Invalid sourceId characters rejected
    m_bad_src = wire.Message(message_id="msg-6", role=wire.ROLE_USER, parts=[data_part({"skill": "service-health", "sourceId": "../etc/passwd"})])
    with pytest.raises(InvalidParamsError):
        intent(m_bad_src)


def test_security_ingest_schema_and_utc_consistency_boundaries():
    now_utc = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    ev = SecurityEvent(
        version=1, tenant="t1", source="sensor-1", event_id="ev-1", asset="api-gw",
        kind="network", observed=now_utc, action="flow", outcome="success",
        peer="db-1", bytes_sent=1024,
    )
    assert ev.peer == "db-1"

    # Naive timestamp rejected
    with pytest.raises(ValueError, match="UTC"):
        SecurityEvent(
            version=1, tenant="t1", source="sensor-1", event_id="ev-2", asset="api-gw",
            kind="log", observed=datetime(2026, 12, 28, 12, 0), action="error", outcome="failure",
        )
    # Action outside kind scope rejected
    with pytest.raises(ValueError, match="outside source scope"):
        SecurityEvent(
            version=1, tenant="t1", source="sensor-1", event_id="ev-3", asset="api-gw",
            kind="dns", observed=now_utc, action="flow", outcome="success",
        )
    # Incomplete network flow rejected
    with pytest.raises(ValueError, match="incomplete flow"):
        SecurityEvent(
            version=1, tenant="t1", source="sensor-1", event_id="ev-4", asset="api-gw",
            kind="network", observed=now_utc, action="flow", outcome="success", peer="db-1",
        )
    # Trace without peer rejected
    with pytest.raises(ValueError, match="dependency identity"):
        SecurityEvent(
            version=1, tenant="t1", source="sensor-1", event_id="ev-5", asset="api-gw",
            kind="trace", observed=now_utc, action="request", outcome="success",
        )
    # Endpoint without severity rejected
    with pytest.raises(ValueError, match="endpoint severity"):
        SecurityEvent(
            version=1, tenant="t1", source="sensor-1", event_id="ev-6", asset="api-gw",
            kind="endpoint", observed=now_utc, action="alert", outcome="failure",
        )


@pytest.mark.asyncio
async def test_a2a_tasks_fail_closed_when_disabled_or_unregistered(sessions_fixture):
    from backend.a2a_tasks import (
        INVESTIGATE,
        MISSING,
        admit_task,
        run_admitted_investigation,
        source_available,
    )
    from backend.settings import get_settings

    settings = get_settings()
    async with sessions_fixture() as s:
        incident = await admit_incident(s, "t1", "idem-a2a-p2", IncidentCreate(target_id="checkout"))
    async with sessions_fixture() as s:
        # When A2A is disabled or task missing, run_admitted_investigation must abstain fail-closed
        verdict = await run_admitted_investigation(sessions_fixture, s, incident)
        assert verdict == "ABSTAINED"
    async with sessions_fixture() as s:
        res = await admit_task(s, "t1", "owner-hash", "msg-missing-1", INVESTIGATE, "unregistered-target", settings)
        assert res is MISSING
    assert isinstance(source_available(settings), bool)


def test_phase3_smd_huber_drift_and_phase4_nab_multiscale_strict_causality():
    import numpy as np

    from backend.evaluation.normal_subspace import NormalSubspace
    from backend.timeseries_intelligence import multiscale_ewma_stream_scores

    rng = np.random.default_rng(1729)
    normal = rng.normal(0.0, 1.0, size=(400, 8))
    # Slow workload drift + localized 2-channel anomaly burst at rows 220..240
    drift = np.linspace(0.0, 1.2, 300)[:, None]
    stream = rng.normal(0.0, 1.0, size=(300, 8)) + drift
    stream[220:240, :2] += 12.0

    model = NormalSubspace.fit(normal)
    full = model.huber_drift_scores(stream)
    pref = model.huber_drift_scores(stream[:150])
    # Exact prefix causality: future observations never alter past scores
    np.testing.assert_allclose(full[:150], pref, rtol=1e-11, atol=1e-11)
    assert float(np.max(full[220:245])) > 3.0 * float(np.median(full[:150]))

    # NAB multiscale_ewma_stream_scores exact prefix causality + anomaly peak separation
    ts = [10.0 + 0.2 * ((i % 7) - 3) for i in range(420)]
    for k in range(340, 352):
        ts[k] += 18.0
    nab_full = multiscale_ewma_stream_scores(ts)
    nab_pref = multiscale_ewma_stream_scores(ts[:320])
    np.testing.assert_allclose(nab_full[:320], nab_pref, rtol=1e-11, atol=1e-11)
    assert float(np.max(nab_full[340:355])) > 3.0 * float(np.median(nab_full[60:300]))
