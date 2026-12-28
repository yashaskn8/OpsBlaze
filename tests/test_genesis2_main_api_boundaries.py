"""Real local API lifecycle/authorization checks against disposable SQLite."""
from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from backend import auth
from backend.api import app
from backend.database import get_session
from backend.models import (
    AdapterEnablement,
    EffectReceipt,
    ExperienceConsent,
    IdentityProviderEvent,
    Incident,
    IncidentPlan,
    ModelAdvisory,
    OutboxEntry,
    OutcomeRevision,
    PolicyAssignment,
    RevokedIdentity,
    TenantExperienceConsent,
)
from backend.settings import Settings, get_settings

TENANT = "main-api-alpha"
OTHER = "main-api-beta"
TOKEN = "genesis-api-operator"
REVIEW_TOKEN = "genesis-api-reviewer"
HEADERS = {"X-Tenant-Id": TENANT, "X-OpsBlaze-Token": TOKEN}
REVIEW = HEADERS | {"X-OpsBlaze-Reviewer-Token": REVIEW_TOKEN}
OTHER_HEADERS = HEADERS | {"X-Tenant-Id": OTHER}
OTHER_REVIEW = OTHER_HEADERS | {"X-OpsBlaze-Reviewer-Token": REVIEW_TOKEN}
ISSUER = "https://fixture-idp.test/"


@pytest.fixture
async def api_client(monkeypatch, sessions_fixture):
    async def get_fixture_session():
        async with sessions_fixture() as session:
            yield session

    settings = Settings(database_url="sqlite+aiosqlite:///:memory:",
                        environment="development", local_token=TOKEN, review_token=REVIEW_TOKEN)
    with monkeypatch.context() as patch:
        patch.setitem(app.dependency_overrides, get_session, get_fixture_session)
        patch.setitem(app.dependency_overrides, get_settings, lambda: settings)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as api:
            yield api


@pytest.fixture
def production(monkeypatch, api_client):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    settings = Settings(environment="production", oidc_issuer=ISSUER, oidc_audience="api",
                        oidc_jwks_url="https://fixture-idp.test/jwks", idp_event_audience="event")
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    monkeypatch.setattr(auth, "signing_key", lambda token, supplied: key.public_key())

    def token(tenant=TENANT, subject="lab-admin", *, roles=("security_admin",), jti=None):
        now = int(time.time())
        claims = {"iss": ISSUER, "sub": subject, "tenant_id": tenant, "iat": now, "exp": now+120}
        if jti is None:
            claims.update(aud="api", roles=list(roles))
        else:
            claims.update(aud="event", jti=jti, event_type="IDENTITY_ACCESS_REVOKED")
        return {"Authorization": "Bearer " + jwt.encode(claims, key, algorithm="RS256", headers={"kid":"local"})}
    return token


async def create_incident(api, key):
    res = await api.post("/v1/incidents", headers=HEADERS | {"Idempotency-Key": key}, json={"target_id":"checkout"})
    assert res.status_code == 202, res.text
    return UUID(res.json()["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["yes", 1, "true"])
async def test_incident_consent_does_not_infer_opt_in_from_non_boolean(api_client, sessions_fixture, value):
    inc = await create_incident(api_client, "consent-strict")
    res = await api_client.post(f"/v1/incidents/{inc}/consent", headers=HEADERS | {"If-Match":"0"},
                                json={"allow":value})
    assert res.status_code == 422, res.text
    async with sessions_fixture() as session:
        assert await session.get(ExperienceConsent, inc) is None
    explicit = await api_client.post(f"/v1/incidents/{inc}/consent", headers=HEADERS | {"If-Match":"0"},
                                     json={"allow":True})
    assert explicit.status_code == 202 and explicit.json()["allowed"] is True
    opted_out = await api_client.post(f"/v1/incidents/{inc}/consent", headers=HEADERS | {"If-Match":"1"},
                                     json={"allow":False})
    assert opted_out.status_code == 202 and opted_out.json()["allowed"] is False


@pytest.mark.asyncio
async def test_tenant_consent_requires_literal_boolean(api_client, production, sessions_fixture):
    admin = production()
    endpoint = "/v1/privacy/experience-consent"
    invalid = await api_client.post(endpoint, headers=admin | {"If-Match":"0"}, json={"allow":1})
    assert invalid.status_code == 422, invalid.text
    async with sessions_fixture() as session:
        assert await session.get(TenantExperienceConsent, TENANT) is None
    accepted = await api_client.post(endpoint, headers=admin | {"If-Match":"0"}, json={"allow":False})
    assert accepted.status_code == 204
    updated = await api_client.post(endpoint, headers=admin | {"If-Match":"1"}, json={"allow":True})
    assert updated.status_code == 204
    own = (await api_client.get(endpoint,headers=admin)).json()
    assert own["allowed"] is True and own["epoch"] == 2


@pytest.mark.asyncio
async def test_lab_enablement_requires_literal_boolean(api_client, production, sessions_fixture):
    admin = production()
    # Never performs an actual enable or connector effect; disablement is a
    # local versioned policy record even when no lab pass exists.
    endpoint = "/v1/adapters/simulator-v1/enablement"
    bad = await api_client.post(endpoint, headers=admin | {"If-Match":"0"},
                                json={"enabled":"false","reason":"local control disablement"})
    assert bad.status_code == 422, bad.text
    async with sessions_fixture() as session:
        assert await session.get(AdapterEnablement, "simulator-v1") is None
    disabled = await api_client.post(endpoint, headers=admin | {"If-Match":"0"},
                                     json={"enabled":False,"reason":"local control disablement"})
    assert disabled.status_code == 202 and not disabled.json()["enabled"]
    assert disabled.json()["scope"] == "LAB_ONLY" and not disabled.json()["production_enablement"]
    enable_without_pass = await api_client.post(endpoint,headers=admin | {"If-Match":"1"},
        json={"enabled":True,"reason":"Literal true still needs lab pass"})
    assert enable_without_pass.status_code == 409 and "LAB_PASS" in enable_without_pass.text
    async with sessions_fixture() as session:
        row = await session.get(AdapterEnablement,"simulator-v1")
        assert not row.enabled and row.version == 1


@pytest.mark.asyncio
async def test_manual_probe_budget_and_handoff_rejections_are_atomic(api_client, sessions_fixture):
    inc = await create_incident(api_client, "probe-bound")
    path = f"/v1/incidents/{inc}"
    async with sessions_fixture.begin() as session:
        row = await session.get(Incident, inc)
        row.status_projection = "AWAITING_APPROVAL"
    state = await api_client.post(path+"/investigate", headers=HEADERS | {"If-Match":"1"})
    assert state.status_code == 409 and "current state" in state.text
    async with sessions_fixture.begin() as session:
        row = await session.get(Incident, inc)
        row.status_projection = "NEEDS_REVIEW"
        row.probe_used = 10000
    budget = await api_client.post(path+"/investigate", headers=HEADERS | {"If-Match":"1"})
    assert budget.status_code == 409 and "budget exhausted" in budget.text
    assert (await api_client.post(path+"/handoff", headers=OTHER_HEADERS | {"If-Match":"1"})).status_code == 404
    async with sessions_fixture() as session:
        row = await session.get(Incident, inc)
        assert row.status_version == 1
        assert await session.scalar(select(func.count()).select_from(OutboxEntry).where(
            OutboxEntry.incident_id==inc, OutboxEntry.kind.in_(("MANUAL_INVESTIGATE","OPERATOR_HANDOFF"))
        )) == 0
    assert (await api_client.post(path+"/handoff", headers=HEADERS | {"If-Match":"1"},
                                  json={"note":"        "})).status_code == 422


@pytest.mark.asyncio
async def test_real_signed_jti_collision_and_unavailable_store_fail_closed(api_client, production, sessions_fixture):
    endpoint = "/v1/security/idp-events"
    one_jti = uuid4().hex
    first = await api_client.post(endpoint, headers=production(tenant=TENANT, subject="one", jti=one_jti))
    assert first.status_code == 202
    conflict = await api_client.post(endpoint, headers=production(tenant=OTHER, subject="two", jti=one_jti))
    assert conflict.status_code == 409 and "identity conflict" in conflict.text
    async with sessions_fixture.begin() as session:
        events = (await session.scalars(select(IdentityProviderEvent))).all()
        assert len(events) == 1 and events[0].tenant_id == TENANT
        assert await session.scalar(select(func.count()).select_from(RevokedIdentity)) == 1
        # Simulate unavailable local event store; no actual service or credential.
        await session.execute(text("DROP TABLE identity_provider_event"))
    failed = await api_client.post(endpoint, headers=production(tenant=OTHER, subject="three", jti=uuid4().hex))
    assert failed.status_code == 503 and "identity revocation store unavailable" in failed.text
    assert "no such table" not in failed.text
    async with sessions_fixture() as session:
        assert await session.scalar(select(func.count()).select_from(RevokedIdentity)) == 1


async def seed_outcome(sessions, inc, *, verified):
    # These local rows stand for a pre-existing adjudication receipt. The test
    # does not manufacture actual operational truth or run an external probe.
    outcome, effect = uuid4(), uuid4()
    async with sessions.begin() as session:
        if not verified:
            session.add(EffectReceipt(id=effect, tenant_id=TENANT, incident_id=inc, target_id="checkout",
                adapter_id="simulator", plan_digest="a"*64, permit_digest="b"*64,
                idempotency_key=f"local-{inc}", fence=1, expected_version=1, state="FAILED", attempt_count=1))
            await session.flush()
        session.add(OutcomeRevision(id=outcome, tenant_id=TENANT, incident_id=inc, revision=1,
            effect_id=None if verified else effect, label="VERIFIED" if verified else "FAILED",
            witness_source="SIMULATOR_WITNESS", observed_version=1, reason="Local qualification fixture",
            reviewer_id="independent-local-witness"))
    return outcome


@pytest.mark.asyncio
async def test_reviewed_learning_candidate_and_rollout_remain_non_authorizing(api_client, sessions_fixture):
    inc = await create_incident(api_client, "learning-failure")
    outcome = await seed_outcome(sessions_fixture, inc, verified=False)
    response = await api_client.post(f"/v1/failures/classify/{outcome}", headers=HEADERS)
    assert response.status_code == 201, response.text
    case = response.json()
    assert case["origin_code"] == "EFFECT_FAILED" and case["review_status"] == "CLASSIFIED"
    review_body = {"corrected_code": "EFFECT_UNKNOWN", "reason": "Unsubstantiated correction"}
    denied = await api_client.post(f'/v1/failures/{case["id"]}/review', headers=REVIEW | {"If-Match":"1"},
                                   json=review_body)
    assert denied.status_code == 409 and "durable facts" in denied.text
    correction = await api_client.post(f'/v1/failures/{case["id"]}/review', headers=REVIEW | {"If-Match":"1"},
                                      json={"corrected_code":"EFFECT_FAILED","reason":"Confirm recorded failed receipt"})
    assert correction.status_code == 202 and correction.json()["classification_version"] == 2
    draft = {"source_cluster_id": correction.json()["cluster_id"], "kind":"CONTEXT_LIMIT",
             "base_policy_id":"deterministic-v1", "change_spec":{"max_context_tokens":512},
             "hypothesis":"Retain bounded context support", "risk":"LOW", "evaluation_manifest_id":"local-smoke"}
    response = await api_client.post("/v1/improvements/draft", headers=HEADERS, json=draft)
    assert response.status_code == 201, response.text
    candidate = response.json()
    assert candidate["state"] == "DRAFT" and candidate["version"] == 1
    path = f'/v1/improvements/{candidate["id"]}/submit'
    assert (await api_client.post(path, headers=HEADERS | {"If-Match":"1"})).status_code == 403
    assert (await api_client.post(path, headers=OTHER_REVIEW | {"If-Match":"1"})).status_code == 404
    assert (await api_client.post(path, headers=REVIEW | {"If-Match":"0"})).status_code == 409
    submitted = await api_client.post(path, headers=REVIEW | {"If-Match":"1"})
    assert submitted.status_code == 202 and submitted.json()["state"] == "EVALUATION_READY"
    assert submitted.json()["reviewed_by"] == "DEV_REVIEWER_CREDENTIAL"
    assert (await api_client.post(path, headers=REVIEW | {"If-Match":"1"})).status_code == 409
    evaluated = await api_client.post("/v1/evaluations", headers=HEADERS, json={"candidate_id":candidate["id"]})
    assert evaluated.status_code == 201, evaluated.text
    manifest = evaluated.json()["id"]
    smoke = await api_client.post(f"/v1/evaluations/{manifest}/run", headers=HEADERS)
    assert smoke.status_code == 202 and smoke.json()["state"] == "SMOKE_PASS", smoke.text
    assert smoke.json()["promotion_eligible"] is False
    stale_review = await api_client.post(f"/v1/evaluations/{manifest}/review",
        headers=REVIEW | {"If-Match":"FROZEN"}, json={"decision":"ACKNOWLEDGED"})
    assert stale_review.status_code == 409
    reviewed = await api_client.post(f"/v1/evaluations/{manifest}/review",
        headers=REVIEW | {"If-Match":"SMOKE_PASS"}, json={"decision":"ACKNOWLEDGED"})
    assert reviewed.status_code == 202 and not reviewed.json()["promotion_eligible"]
    bundled = await api_client.post("/v1/policies",headers=HEADERS,
        json={"candidate_id":candidate["id"],"evaluation_manifest_id":manifest})
    assert bundled.status_code == 201 and bundled.json()["state"] == "DRAFT", bundled.text
    assert not bundled.json()["promotion_eligible"]
    rollout = await api_client.post("/v1/rollouts", headers=HEADERS,
        json={"bundle_id":bundled.json()["id"],"cohort_percent":5})
    assert rollout.status_code == 201 and not rollout.json()["exposure_enabled"], rollout.text
    rpath = f'/v1/rollouts/{rollout.json()["id"]}'
    assert (await api_client.post("/v1/rollouts",headers=OTHER_HEADERS,
        json={"bundle_id":bundled.json()["id"],"cohort_percent":5})).status_code == 409
    stale_rehearsal = await api_client.post(rpath+"/rehearse",headers=HEADERS | {"If-Match":"0"},
        json={"incident_ids":[str(inc)],"inject_unsafe":False})
    assert stale_rehearsal.status_code == 409
    foreign_rehearsal = await api_client.post(rpath+"/rehearse",headers=OTHER_HEADERS | {"If-Match":"1"},
        json={"incident_ids":[str(inc)],"inject_unsafe":False})
    assert foreign_rehearsal.status_code == 404
    assert (await api_client.get(rpath+"/preview", headers=OTHER_HEADERS, params={"incident_id":str(inc)})).status_code == 404
    preview = await api_client.get(rpath+"/preview", headers=HEADERS, params={"incident_id":str(inc)})
    assert preview.json()["preview_only"] and not preview.json()["exposure_enabled"]
    shadow = await api_client.post(rpath+f"/shadow/{inc}", headers=HEADERS)
    assert shadow.status_code == 202 and shadow.json()["preview_only"], shadow.text
    assert not shadow.json()["exposure_enabled"]
    assert (await api_client.post(rpath+"/pause", headers=REVIEW | {"If-Match":"0"})).status_code == 409
    paused = await api_client.post(rpath+"/pause", headers=REVIEW | {"If-Match":"1"})
    assert paused.status_code == 202 and paused.json()["state"] == "PAUSED"
    assert (await api_client.post(rpath+f"/shadow/{inc}", headers=HEADERS)).status_code == 409
    rolled = await api_client.post(rpath+"/rollback", headers=REVIEW | {"If-Match":"2"})
    assert rolled.status_code == 202 and rolled.json()["state"] == "ROLLED_BACK"
    assert not rolled.json()["exposure_enabled"]
    # Nothing additional was executed; the sole effect is the initial local
    # fixture receipt. Policy remains incumbent.
    async with sessions_fixture() as session:
        assert await session.scalar(select(func.count()).select_from(EffectReceipt)) == 1
        assignment = await session.get(PolicyAssignment, (TENANT, inc))
        assert assignment.bundle_id is None and assignment.rollout_id is None


@pytest.mark.asyncio
async def test_experience_lesson_and_dispute_lifecycle_requires_current_evidence(api_client, sessions_fixture):
    inc = await create_incident(api_client, "learning-consent")
    outcome = await seed_outcome(sessions_fixture, inc, verified=True)
    path = f"/v1/incidents/{inc}"
    # Native-only witness must fail closed in SQLite. No external collector.
    witness = await api_client.post(path+"/outcomes/repolens", headers=REVIEW,
                                   json={"before_sha256":"a"*64,"after_sha256":"b"*64})
    assert witness.status_code == 409 and "native development lab" in witness.text
    capture = path+"/experiences/capture"
    assert (await api_client.post(capture, headers=HEADERS)).status_code == 409
    consent = await api_client.post(path+"/consent", headers=HEADERS | {"If-Match":"0"},json={"allow":True})
    assert consent.status_code == 202
    assert (await api_client.post(path+"/consent", headers=HEADERS | {"If-Match":"0"},json={"allow":False})).status_code == 409
    first = await api_client.post(capture, headers=HEADERS)
    assert first.status_code == 201 and first.json()["status"] == "VALID", first.text
    capsule = first.json()["id"]
    reissued = await api_client.post(capture, headers=HEADERS)
    assert reissued.json()["id"] == capsule
    lesson = await api_client.post("/v1/lessons", headers=HEADERS,
        json={"source_capsule_id":capsule,"rule_id":"PROBE_HEALTH_FIRST"})
    assert lesson.status_code == 201 and lesson.json()["status"] == "DRAFT", lesson.text
    lesson_path = f'/v1/lessons/{lesson.json()["id"]}'
    assert (await api_client.post(lesson_path+"/validate", headers=OTHER_REVIEW | {"If-Match":"1"})).status_code == 404
    assert (await api_client.post(lesson_path+"/activate", headers=OTHER_REVIEW | {"If-Match":"1"})).status_code == 404
    validated = await api_client.post(lesson_path+"/validate", headers=REVIEW | {"If-Match":"1"})
    assert validated.status_code == 202 and validated.json()["status"] == "VALIDATED"
    # Simulator lesson cannot be activated as a RepoLens lesson.
    activation = await api_client.post(lesson_path+"/activate", headers=REVIEW | {"If-Match":"2"})
    assert activation.status_code == 409 and "current RepoLens witness" in activation.text
    stale_revoke = await api_client.post(lesson_path+"/revoke", headers=REVIEW | {"If-Match":"1"})
    assert stale_revoke.status_code == 409 and "stale lesson version" in stale_revoke.text
    revoked = await api_client.post(lesson_path+"/revoke", headers=REVIEW | {"If-Match":"2"})
    assert revoked.status_code == 202 and revoked.json()["status"] == "REVOKED"
    qpath = f"/v1/experiences/{capsule}/quarantine"
    assert (await api_client.post(qpath, headers=HEADERS | {"If-Match":"2"})).status_code == 409
    quarantined = await api_client.post(qpath, headers=HEADERS | {"If-Match":"1"})
    assert quarantined.status_code == 202 and quarantined.json()["status"] == "QUARANTINED"
    dispute = f"/v1/outcomes/{outcome}/feedback"
    assert (await api_client.post(dispute, headers=REVIEW | {"If-Match":"0"},
                                  json={"reason":"Wrong outcome revision"})).status_code == 409
    disputed = await api_client.post(dispute, headers=REVIEW | {"If-Match":"1"},
                                     json={"reason":"Independent local dispute"})
    assert disputed.status_code == 202 and disputed.json()["label"] == "DISPUTED"
    assert (await api_client.post(capture, headers=HEADERS)).status_code == 409
    assert (await api_client.post(f"/v1/failures/classify/{outcome}", headers=HEADERS)).status_code == 409
    async with sessions_fixture() as session:
        revisions = (await session.scalars(select(OutcomeRevision).where(
            OutcomeRevision.incident_id==inc).order_by(OutcomeRevision.revision))).all()
        assert [(r.revision,r.label) for r in revisions] == [(1,"VERIFIED"),(2,"DISPUTED")]
        assert await session.scalar(select(func.count()).select_from(EffectReceipt)) == 0


@pytest.mark.asyncio
async def test_actual_resource_bounds_and_advisory_read(api_client, sessions_fixture):
    # These endpoints are bounded, with consistent read-only scope even when
    # metadata from a previous legitimate local advisory is present.
    assert (await api_client.get("/v1/reservations/" + "a"*257, headers=HEADERS)).status_code == 422
    assert (await api_client.get("/v1/adapters/" + "a"*49 + "/conformance", headers=HEADERS)).status_code == 422
    inc = await create_incident(api_client, "advisory-scope")
    async with sessions_fixture.begin() as session:
        session.add(ModelAdvisory(incident_id=inc, tenant_id=TENANT, model_id="local-archived",
            state="FAILED", next_probe=None, reason_code="UNAVAILABLE", tokens_reserved=10, tokens_used=0))
    own = await api_client.get(f"/v1/incidents/{inc}/advisory", headers=HEADERS)
    assert own.status_code == 200 and own.json()["tokens_used"] == 0
    assert own.json()["model_id"] == "local-archived"
    assert (await api_client.get(f"/v1/incidents/{inc}/advisory", headers=OTHER_HEADERS)).status_code == 404
    event_path = f"/v1/incidents/{inc}/stream"
    assert (await api_client.get(event_path+"?after_id=1",headers=HEADERS | {"Last-Event-ID":"9223372036854775808"})).status_code == 400
    assert (await api_client.get(event_path+"?after_id=1",headers=OTHER_HEADERS | {"Last-Event-ID":"2"})).status_code == 404
    # No model inference/service call or real-world effect was performed.
    assert (await api_client.get(f"/v1/incidents/{inc}/effects", headers=HEADERS)).json() == []


@pytest.mark.asyncio
async def test_stale_approval_and_refresh_do_not_modify_owned_evidence(api_client, sessions_fixture, monkeypatch):
    from backend.models import ApprovalGrant, Evidence, ProbeCall

    inc = await create_incident(api_client, "revocation-boundary")
    plan, grant = uuid4(), uuid4()
    async with sessions_fixture.begin() as session:
        session.add(IncidentPlan(id=plan,tenant_id=TENANT,incident_id=inc,target_id="checkout",
            action_id="SIMULATOR_MARK_HEALTHY",plan_digest="d"*64,expected_version=1,
            evidence_ids=[],status="APPROVED",version=2,review_epoch=1))
        await session.flush()
        session.add(ApprovalGrant(id=grant,tenant_id=TENANT,plan_id=plan,plan_digest="d"*64,
            reviewer_id="DEV_REVIEWER_CREDENTIAL",scope="SIMULATOR_MARK_HEALTHY",decision="APPROVE",
            state="APPROVED",version=1,reason="Local fixture approval review",
            expires_at=datetime.now(UTC)+timedelta(minutes=5)))
    path = f"/v1/approvals/{grant}/revoke"
    reason = {"reason":"Revoke local pending approval"}
    cross = await api_client.post(path, headers=OTHER_REVIEW | {"If-Match":"1"},json=reason)
    assert cross.status_code == 404
    stale = await api_client.post(path, headers=REVIEW | {"If-Match":"2"},json=reason)
    assert stale.status_code == 409
    accepted = await api_client.post(path, headers=REVIEW | {"If-Match":"1"},json=reason)
    assert accepted.status_code == 202 and accepted.json()["state"] == "REVOKED"
    assert accepted.json()["version"] == 2
    # Call the actual gateway with its isolated DB seam, rather than faking
    # an externally refreshed evidence row.
    monkeypatch.setattr("backend.database.get_session_maker", lambda: sessions_fixture)
    refresh = await api_client.post(f"/v1/incidents/{inc}/evidence/{uuid4()}/refresh",headers=HEADERS)
    assert refresh.status_code == 409 and "cannot be refreshed" in refresh.text
    async with sessions_fixture() as session:
        assert (await session.get(IncidentPlan,plan)).status == "REVOKED"
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 0
        assert await session.scalar(select(func.count()).select_from(ProbeCall)) == 0
        assert await session.scalar(select(func.count()).select_from(EffectReceipt)) == 0


@pytest.mark.asyncio
async def test_read_only_reconciliation_rejects_unsupported_adapter_and_legacy_policy(api_client, sessions_fixture):
    inc = await create_incident(api_client,"unsupported-effect")
    effect = uuid4()
    async with sessions_fixture.begin() as session:
        session.add(EffectReceipt(id=effect,tenant_id=TENANT,incident_id=inc,target_id="checkout",
            adapter_id="legacy-unsupported",plan_digest="d"*64,permit_digest="a"*64,
            idempotency_key="local-legacy-effect",fence=1,expected_version=1,state="UNKNOWN",attempt_count=1))
        # Pre-existing historical row without any pinned policy is explicitly
        # unexecutable. Do not infer authority from a missing assignment.
        assignment = await session.get(PolicyAssignment,(TENANT,inc))
        await session.delete(assignment)
    reconcile = await api_client.post(f"/v1/effects/{effect}/reconcile",headers=HEADERS)
    assert reconcile.status_code == 409 and "unsupported adapter" in reconcile.text
    policy = await api_client.get(f"/v1/incidents/{inc}/policy",headers=HEADERS)
    assert policy.json() == {"state":"UNPINNED","execution_enabled":False}
    async with sessions_fixture() as session:
        stored = await session.get(EffectReceipt,effect)
        assert stored.state == "UNKNOWN" and stored.attempt_count == 1


@pytest.mark.asyncio
async def test_identity_self_revocation_and_production_conformance_fail_closed(api_client, production, sessions_fixture):
    admin = production(subject="independent-admin")
    actor = "oidc:" + hashlib.sha256(f"{ISSUER}|independent-admin".encode()).hexdigest()[:32]
    denied = await api_client.post(f"/v1/security/identities/{actor}/revoke",headers=admin,
                                    json={"reason":"Local self-revocation request"})
    assert denied.status_code == 403 and "cannot self-revoke" in denied.text
    unsupported = await api_client.post("/v1/adapters/external-fixture/enablement",
        headers=admin | {"If-Match":"0"},json={"enabled":True,"reason":"Explicit lab scope refusal"})
    assert unsupported.status_code == 403 and "external adapter enablement" in unsupported.text
    op = production(subject="operator", roles=("operator",))
    result = await api_client.post("/v1/adapters/simulator/conformance/run",headers=op)
    assert result.status_code == 403 and "development mode" in result.text
    async with sessions_fixture() as session:
        assert await session.scalar(select(func.count()).select_from(RevokedIdentity)) == 0
        assert await session.scalar(select(func.count()).select_from(AdapterEnablement)) == 0


@pytest.mark.asyncio
async def test_review_acknowledgement_and_missing_experiment_report(api_client, sessions_fixture):
    inc = await create_incident(api_client,"ack-review")
    async with sessions_fixture.begin() as session:
        row = await session.get(Incident, inc)
        row.status_projection = "NEEDS_REVIEW"
    path = f"/v1/incidents/{inc}/acknowledge"
    denied = await api_client.post(path,headers=HEADERS | {"If-Match":"1"})
    assert denied.status_code == 409 and "not awaiting review" in denied.text
    async with sessions_fixture.begin() as session:
        row = await session.get(Incident, inc)
        assert row.status_version == 1
        row.status_projection = "AWAITING_APPROVAL"
    response = await api_client.post(path, headers=HEADERS | {"If-Match":"1"})
    assert response.status_code == 202 and response.json()["status_version"] == 2
    async with sessions_fixture() as session:
        intent = await session.scalar(select(OutboxEntry).where(
            OutboxEntry.incident_id==inc,OutboxEntry.kind=="ACKNOWLEDGE_REVIEW"))
        assert intent is not None
    assert (await api_client.get(f"/v1/experiments/{uuid4()}/results",headers=HEADERS)).status_code == 404


@pytest.mark.asyncio
async def test_native_only_and_corrupt_manifest_do_not_bypass_smoke(api_client, sessions_fixture):
    from backend.models import EvaluationManifest, FailureCase

    inc = await create_incident(api_client, "corrupt-manifest")
    outcome = await seed_outcome(sessions_fixture, inc, verified=False)
    case = (await api_client.post(f"/v1/failures/classify/{outcome}",headers=HEADERS)).raise_for_status().json()
    draft = (await api_client.post("/v1/improvements/draft",headers=HEADERS,json={
        "source_cluster_id":case["cluster_id"],"kind":"CONTEXT_LIMIT","base_policy_id":"deterministic-v1",
        "change_spec":{"max_context_tokens":512},"hypothesis":"Local frozen smoke witness","risk":"LOW",
        "evaluation_manifest_id":"local-run"})).raise_for_status().json()
    candidate = draft["id"]
    assert (await api_client.post(f"/v1/improvements/{candidate}/submit",
        headers=REVIEW | {"If-Match":"1"})).status_code == 202
    registered = (await api_client.post("/v1/evaluations",headers=HEADERS,
                                        json={"candidate_id":candidate})).raise_for_status().json()
    manifest = UUID(registered["id"])
    async with sessions_fixture.begin() as session:
        stored = await session.get(EvaluationManifest,manifest)
        stored.state = "CORRUPTED"
    failed = await api_client.post(f"/v1/evaluations/{manifest}/run",headers=HEADERS)
    assert failed.status_code == 409 and "invalid state" in failed.text
    assert (await api_client.post("/v1/policies",headers=HEADERS,json={
        "candidate_id":candidate,"evaluation_manifest_id":str(manifest)
    })).status_code == 409
    async with sessions_fixture() as session:
        assert (await session.get(EvaluationManifest,manifest)).state == "CORRUPTED"
        assert await session.scalar(select(func.count()).select_from(FailureCase)) == 1


@pytest.mark.asyncio
async def test_tenant_consent_store_integrity_failure_is_atomic(api_client, production, sessions_fixture):
    # A local constraint failure exercises the real transactional handler,
    # not an arbitrary exception stub or an actual concurrent service.
    async with sessions_fixture.begin() as session:
        await session.execute(text("""
            CREATE TRIGGER reject_consent BEFORE INSERT ON tenant_experience_consent
            BEGIN SELECT RAISE(ABORT, 'local constraint fault'); END
        """))
    endpoint = "/v1/privacy/experience-consent"
    admin = production()
    failure = await api_client.post(endpoint,headers=admin | {"If-Match":"0"},json={"allow":True})
    assert failure.status_code == 409 and "version changed" in failure.text
    assert "local constraint fault" not in failure.text
    async with sessions_fixture.begin() as session:
        assert await session.get(TenantExperienceConsent,TENANT) is None
        await session.execute(text("DROP TRIGGER reject_consent"))
    valid = await api_client.post(endpoint,headers=admin | {"If-Match":"0"},json={"allow":False})
    assert valid.status_code == 204


@pytest.mark.asyncio
async def test_local_conformance_report_retains_no_production_enablement(api_client):
    before = await api_client.get("/v1/adapters/simulator/conformance",headers=HEADERS)
    assert before.json() == {"state":"UNTESTED","production_enablement":False}
    run = await api_client.post("/v1/adapters/simulator/conformance/run",headers=HEADERS)
    assert run.status_code == 201, run.text
    assert run.json()["adapter_id"] == "simulator-v1" and not run.json()["production_enablement"]
    report = await api_client.get("/v1/adapters/simulator/conformance",headers=HEADERS)
    assert report.json()["run_id"] == run.json()["run_id"]
    assert report.json()["results"] and not report.json()["production_enablement"]
