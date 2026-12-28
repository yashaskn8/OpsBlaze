"""Comprehensive API route & domain failure/edge-branch coverage."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import alert_triage as at
from backend.adapters.simulator import EffectIdentityConflict, Permit, SimulatorAdapter
from backend.api import app
from backend.auth import (
    Principal,
    get_principal,
    local_operator,
    local_reviewer,
    local_security_admin,
    local_tenant,
)
from backend.database import get_session
from backend.effects.gateway import prepare_receipt, reconcile_effect
from backend.evaluation import smoke
from backend.incident_coordination import (
    CoordinationConflict,
    CoordinationEdit,
    edit_coordination,
    project_coordination,
)
from backend.learning import failures
from backend.models import Base, EffectReceipt
from backend.operational_governance import (
    AUDIT_CATEGORIES,
    activity_report,
    attention_page,
    audit_page,
    source_inventory,
)
from backend.schemas import IncidentCreate
from backend.services import RateLimited, admit_incident
from backend.settings import Settings, get_settings


def _file_sessions(tmp_path, name="cov.db"):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    return engine, sessions


def _seed_triage_report(with_metrics=False):
    from test_monitoring_projection import fixture

    obs, _ = fixture()
    if not with_metrics:
        obs.pop("service_evidence", None)
    else:
        obs["alerts"] = []
        obs["service_evidence"]["services"]["private-service"]["firing"] = 0
    return obs


_NOT_FOUND_ROUTES = [
    ("GET", f"/v1/incidents/{uuid4()}", None, {}),
    ("POST", f"/v1/incidents/{uuid4()}/cancel", None, {"If-Match": '"1"'}),
    ("POST", f"/v1/incidents/{uuid4()}/acknowledge", None, {"If-Match": '"1"'}),
    ("GET", f"/v1/incidents/{uuid4()}/investigation", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/evidence", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/evidence/page", None, {}),
    ("POST", f"/v1/incidents/{uuid4()}/evidence/{uuid4()}/refresh", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/evidence/lifecycle", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/context-manifests", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/hypotheses", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/hypotheses/page", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/investigation/metrics", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/capabilities", None, {}),
    ("POST", f"/v1/incidents/{uuid4()}/capabilities/simulator.health/revoke", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/effects", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/plans", None, {}),
    ("POST", f"/v1/plans/{uuid4()}/decisions", {"decision": "APPROVE", "reason": "approved locally"}, {"If-Match": '"1"'}),
    ("GET", "/v1/targets/missing-target/simulator", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/outcomes", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/recovery-timing", None, {}),
    ("POST", f"/v1/outcomes/{uuid4()}/feedback", {"reason": "outcome check failed"}, {"If-Match": '"1"'}),
    ("GET", f"/v1/incidents/{uuid4()}/lineage", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/lineage/records", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/lineage/record/hypothesis/{uuid4()}", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/traces/{'a'*32}", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/route", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/events", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/advisory", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/assessments", None, {}),
    ("GET", f"/v1/incidents/{uuid4()}/policy", None, {}),
    ("GET", f"/v1/plans/{uuid4()}", None, {}),
    ("GET", f"/v1/operations/incidents/{uuid4()}", None, {}),
    ("PUT", f"/v1/operations/incidents/{uuid4()}/coordination",
     {"severity": "SEV2", "owner_team": "sre", "ack_target_minutes": 15, "resolve_target_minutes": 60, "acknowledge": True},
     {"If-Match": '"0"'}),
    ("POST", "/v1/operations/dead-letters/99999/acknowledge", None, {"If-Match": '"1"'}),
    ("POST", "/v1/operations/dead-letters/99999/redrive", {"reason": "STORE_RESTORED"}, {"If-Match": '"1"'}),
    ("GET", f"/v1/failure-clusters/{uuid4()}", None, {}),
    ("POST", f"/v1/failures/classify/{uuid4()}", None, {}),
    ("POST", f"/v1/improvements/{uuid4()}/submit", None, {"If-Match": '"1"'}),
    ("POST", f"/v1/lessons/{uuid4()}/validate", None, {}),
    ("POST", f"/v1/lessons/{uuid4()}/revoke", {"reason": "revoked for check"}, {}),
    ("GET", f"/v1/evaluations/{uuid4()}", None, {}),
    ("POST", f"/v1/evaluations/{uuid4()}/run", None, {}),
    ("GET", f"/v1/evaluations/{uuid4()}/trials", None, {}),
    ("POST", f"/v1/evaluations/{uuid4()}/review", {"decision": "ACKNOWLEDGED"}, {"If-Match": '"SMOKE_PASS"'}),
    ("POST", f"/v1/approvals/{uuid4()}/revoke", {"reason": "revoked by admin"}, {"If-Match": '"1"'}),
    ("POST", f"/v1/effects/{uuid4()}/reconcile", None, {}),
]


def test_api_404_routes_and_headers(tmp_path):
    import asyncio

    engine, sessions = _file_sessions(tmp_path, "api404.db")
    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(_init())

    async def override_session():
        async with sessions() as s:
            yield s

    settings = Settings(environment="development", local_token="cov-tok", review_token="cov-rev")
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_principal] = lambda: Principal(tenant_id="t-cov", subject="op-1", roles=frozenset({"operator", "reviewer", "security_admin"}))
    app.dependency_overrides[local_tenant] = lambda: "t-cov"
    app.dependency_overrides[local_operator] = lambda: "op-1"
    app.dependency_overrides[local_reviewer] = lambda: "rev-1"
    app.dependency_overrides[local_security_admin] = lambda: "sec-1"
    try:
        with TestClient(app) as client:
            for method, path, body, headers in _NOT_FOUND_ROUTES:
                resp = client.request(method, path, json=body, headers=headers)
                assert resp.status_code in (404, 422), (method, path, resp.status_code, resp.text)
                assert resp.headers.get("x-content-type-options") == "nosniff"
                assert resp.headers.get("x-frame-options") == "DENY"
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_api_endpoints_happy_and_error_branches(tmp_path, monkeypatch):
    import asyncio

    engine, sessions = _file_sessions(tmp_path, "apifull.db")
    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(_init())

    async def override_session():
        async with sessions() as s:
            yield s

    settings = Settings(
        environment="development", local_token="cov-tok", review_token="cov-rev",
        oidc_issuer="https://idp.local", oidc_audience="ops-api",
        oidc_jwks_url="https://idp.local/jwks", idp_event_audience="ops-events",
    )
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_principal] = lambda: Principal(tenant_id="t-cov", subject="op-1", roles=frozenset({"operator", "reviewer", "security_admin"}))
    app.dependency_overrides[local_tenant] = lambda: "t-cov"
    app.dependency_overrides[local_operator] = lambda: "op-1"
    app.dependency_overrides[local_reviewer] = lambda: "rev-1"
    app.dependency_overrides[local_security_admin] = lambda: "sec-1"
    try:
        with TestClient(app) as client:
            assert client.get("/healthz").json() == {"status": "ok"}
            assert client.get("/release-profile").status_code == 200
            assert client.get("/v1/auth/me").json()["tenant_id"] == "t-cov"
            assert client.get("/v1/tools/catalog").status_code == 200
            assert client.get("/v1/operations/queues").status_code == 200
            assert client.get("/v1/operations/dead-letters").status_code == 200
            assert client.get("/v1/operations/incidents").status_code == 200
            assert client.get("/v1/operations/attention").status_code == 200
            assert client.get("/v1/operations/sources").status_code == 200
            assert client.get("/v1/operations/report").status_code == 200
            assert client.get("/v1/operations/runbooks").status_code == 200
            assert client.get("/v1/operations/audit").status_code == 200
            assert client.get("/v1/operations/learning-health").status_code == 200
            assert client.get("/v1/operations/model-budget").status_code == 200
            assert client.get("/v1/reservations").status_code == 200
            assert client.get("/v1/experiments").status_code == 200
            assert client.get("/v1/failures").status_code == 200
            assert client.get("/v1/failures/page").status_code == 200
            assert client.get("/v1/failure-clusters").status_code == 200
            assert client.get("/v1/improvements").status_code == 200
            assert client.get("/v1/improvements/page").status_code == 200
            assert client.get("/v1/lessons?target_id=api").status_code == 200
            assert client.get("/v1/privacy/export").status_code == 200
            assert client.get("/v1/privacy/experience-consent").status_code == 200
            assert client.get("/v1/adapters/simulator/conformance").status_code == 200
            assert client.get("/v1/health/ready").status_code == 200
            app.dependency_overrides[get_settings] = lambda: Settings(
                environment="production", local_token="cov-tok", review_token="cov-rev",
                oidc_issuer="https://idp.local", oidc_audience="ops-api",
                oidc_jwks_url="https://idp.local/jwks", idp_event_audience="ops-events",
            )
            assert client.get("/v1/health/ready").status_code == 503
            app.dependency_overrides[get_settings] = lambda: settings

            # Blank Idempotency-Key -> 422; valid create -> 202
            assert client.post("/v1/incidents", json={"target_id": "api"}, headers={"Idempotency-Key": "   "}).status_code == 422
            created = client.post("/v1/incidents", json={"target_id": "api"}, headers={"Idempotency-Key": "k-api-1"})
            assert created.status_code == 202
            inc_id = created.json()["id"]
            assert client.get(f"/v1/incidents/{inc_id}").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/evidence").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/evidence/page").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/evidence/lifecycle").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/context-manifests").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/hypotheses").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/hypotheses/page").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/investigation/metrics").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/capabilities").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/effects").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/plans").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/outcomes").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/recovery-timing").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/route").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/events").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/advisory").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/assessments").status_code == 200
            assert client.get(f"/v1/incidents/{inc_id}/policy").status_code == 200
            assert client.get(f"/v1/operations/incidents/{inc_id}").status_code == 200

            # Bad If-Match -> 400/422; coordination edit -> 200 then conflict 409
            assert client.post(f"/v1/incidents/{inc_id}/cancel", headers={"If-Match": '"abc"'}).status_code == 400
            assert client.post(f"/v1/incidents/{inc_id}/acknowledge", headers={"If-Match": '"abc"'}).status_code == 400
            assert client.post(f"/v1/plans/{uuid4()}/decisions", json={"decision": "APPROVE"}, headers={"If-Match": '"abc"'}).status_code == 400
            assert client.post("/v1/operations/dead-letters/0/acknowledge", headers={"If-Match": '"1"'}).status_code == 422
            assert client.post("/v1/operations/dead-letters/1/acknowledge", headers={"If-Match": '"abc"'}).status_code == 400
            assert client.post("/v1/operations/dead-letters/0/redrive", json={"reason": "STORE_RESTORED"}, headers={"If-Match": '"1"'}).status_code == 422
            assert client.post("/v1/operations/dead-letters/1/redrive", json={"reason": "STORE_RESTORED"}, headers={"If-Match": '"abc"'}).status_code == 400
            assert client.put(f"/v1/operations/incidents/{inc_id}/coordination", json={"severity": "SEV1", "owner_team": "core", "ack_target_minutes": 10, "resolve_target_minutes": 30, "acknowledge": False}, headers={"If-Match": '"abc"'}).status_code == 422
            assert client.put(f"/v1/operations/incidents/{inc_id}/coordination", json={"severity": "SEV1", "owner_team": "core", "ack_target_minutes": 10, "resolve_target_minutes": 30, "acknowledge": True}, headers={"If-Match": '"0"'}).status_code == 200
            assert client.put(f"/v1/operations/incidents/{inc_id}/coordination", json={"severity": "SEV2", "owner_team": "core", "ack_target_minutes": 10, "resolve_target_minutes": 30, "acknowledge": False}, headers={"If-Match": '"0"'}).status_code == 409

            # IdempotencyConflict (409) & RateLimited (429) handlers
            assert client.post("/v1/incidents", json={"target_id": "other"}, headers={"Idempotency-Key": "k-api-1"}).status_code == 409
            monkeypatch.setattr("backend.api.admit_incident", AsyncMock(side_effect=RateLimited("busy")))
            assert client.post("/v1/incidents", json={"target_id": "api"}, headers={"Idempotency-Key": "k-rate"}).status_code == 429

            # IdP security-event branches: 503 when development, then production + bad tokens
            assert client.post("/v1/security/idp-events").status_code == 503
            prod_settings = Settings(
                environment="production", oidc_issuer="https://idp.local", oidc_audience="ops-api",
                oidc_jwks_url="https://idp.local/jwks", idp_event_audience="ops-events",
            )
            app.dependency_overrides[get_settings] = lambda: prod_settings
            assert client.post("/v1/security/idp-events").status_code == 401
            assert client.post("/v1/security/idp-events", headers={"Authorization": "Bearer bad token"}).status_code == 401
            monkeypatch.setattr("backend.security.idp_events.verify_identity_event", lambda *_a, **_kw: (_ for _ in ()).throw(jwt.PyJWTError("bad")))
            assert client.post("/v1/security/idp-events", headers={"Authorization": "Bearer x.y.z"}).status_code == 401
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_alert_triage_investigate_and_validation_branches(monkeypatch):
    # Bad inputs to metric_context & validate_finish
    with pytest.raises(ValueError, match="invalid service evidence"):
        at.metric_context({"service_evidence": {"version": 2}})
    bad_signals_report = _seed_triage_report(with_metrics=True)
    bad_signals_report["service_evidence"]["services"]["private-service"]["firing"] = "bad"
    with pytest.raises(ValueError, match="invalid|counts"):
        at.metric_context(bad_signals_report)

    with pytest.raises(ValueError):
        at.validate_finish({"decision": "ABSTAIN"}, set(), {"firing": {"total": 0}, "pending": {"total": 0}})
    with pytest.raises(ValueError, match="metric evidence required"):
        at.validate_finish(
            {"decision": "REVIEW_METRICS", "evidence": ["overview"]},
            {"overview", "signals"},
            {"firing": {"total": 0}, "pending": {"total": 0}},
            signals=[{"signals": {"errors": "BREACHED"}}],
        )

    # investigate(): happy path with metrics + signals
    report = _seed_triage_report(with_metrics=True)
    calls = iter([
        {"status": "completed", "usage": {"input_tokens": 10, "output_tokens": 5},
         "output": [{"type": "function_call", "name": "overview", "call_id": "c1", "arguments": "{}"}]},
        {"status": "completed", "usage": {"input_tokens": 10, "output_tokens": 5},
         "output": [{"type": "function_call", "name": "inspect_signals", "call_id": "c2", "arguments": "{}"}]},
        {"status": "completed", "usage": {"input_tokens": 10, "output_tokens": 5},
         "output": [{"type": "function_call", "name": "finish", "call_id": "c3",
                     "arguments": json.dumps({"decision": "REVIEW_METRICS", "evidence": ["overview", "signals"]})}]},
    ])
    ok = await at.investigate(report, "gpt-5", AsyncMock(side_effect=lambda _p: next(calls)))
    assert ok["status"] == "COMPLETED" and ok["reference_agreement"] is True

    # investigate(): repeated call_id fails closed
    bad_ask = AsyncMock(return_value={
        "status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
        "output": [{"type": "function_call", "name": "unknown", "call_id": "c1", "arguments": "{}"}],
    })
    failed = await at.investigate(_seed_triage_report(), "gpt-5", bad_ask)
    assert failed["status"] == "FAILED_CLOSED"

    # investigate(): TURN_LIMIT when loop finishes max turns without calling finish
    monkeypatch.setattr(at, "MAX_TURNS", 3)
    turn_calls = iter([
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
         "output": [{"type": "function_call", "name": "overview", "call_id": "c1", "arguments": "{}"}]},
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
         "output": [{"type": "function_call", "name": "inspect_state", "call_id": "c2", "arguments": '{"state":"firing"}'}]},
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
         "output": [{"type": "function_call", "name": "inspect_signals", "call_id": "c3", "arguments": "{}"}]},
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
         "output": [{"type": "function_call", "name": "inspect_state", "call_id": "c4", "arguments": '{"state":"pending"}'}]},
    ])
    tl = await at.investigate(report, "gpt-5", AsyncMock(side_effect=lambda _p: next(turn_calls)))
    assert tl["status"] == "TURN_LIMIT"


@pytest.mark.asyncio
async def test_learning_failures_coordination_governance_and_effects_branches(tmp_path):
    assert failures.classify("VERIFIED", "VERIFIED") == ("NONE", "NOT_A_FAILURE")
    assert failures.classify("DISPUTED", "FAILED") == ("OUTCOME_DISPUTED", "UNCERTAIN")
    assert failures.classify("FAILED", "UNKNOWN") == ("EFFECT_UNKNOWN", "CLASSIFIED")
    assert failures.classify("FAILED", "FAILED") == ("EFFECT_FAILED", "CLASSIFIED")
    assert failures.classify("FAILED", "OTHER") == ("UNCLASSIFIED", "UNCERTAIN")

    with pytest.raises(failures.FailureConflict):
        failures.validate_change("PROBE_ORDER", [])  # type: ignore[arg-type]
    with pytest.raises(failures.FailureConflict):
        failures.validate_change("UNKNOWN_KIND", {})
    failures.validate_change("CONTEXT_LIMIT", {"max_context_tokens": 128})
    failures.validate_change("ROUTE_SWITCH", {"strategy": "deterministic"})

    engine, sessions = _file_sessions(tmp_path, "dom.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with sessions() as s:
            inc = await admit_incident(s, "t-d", "k-d1", IncidentCreate(target_id="svc-d"))
            inc_id = inc.id
            inc2 = await admit_incident(s, "t-d", "k-d2", IncidentCreate(target_id="svc-d"))
            inc2_id = inc2.id
            assert await failures.record_case(s, "t-d", uuid4()) is None

            # Coordination project branches (MET / MISSED / CLOSED_UNMET / OVERDUE / OPEN)
            now = datetime.now(UTC)
            with pytest.raises(ValueError):
                CoordinationEdit(severity="SEV1", owner_team="sre", ack_target_minutes=20, resolve_target_minutes=10)
            res = await edit_coordination(
                s, "t-d", inc_id, "op-1", 0,
                CoordinationEdit(severity="SEV1", owner_team="sre", ack_target_minutes=5, resolve_target_minutes=15, acknowledge=True),
            )
            assert res["ack_target"]["state"] == "MET"
            with pytest.raises(CoordinationConflict):
                await edit_coordination(s, "t-d", inc_id, "op-1", -1, CoordinationEdit(severity="SEV1", owner_team="sre", ack_target_minutes=5, resolve_target_minutes=15))

            # Governance projections across categories & bounds
            for cat in AUDIT_CATEGORIES:
                page = await audit_page(s, "t-d", cat, "24h", 10, now=now + timedelta(minutes=1), query="sev")
                assert page["category"] == cat
            attn = await attention_page(s, "t-d", 10, now=now + timedelta(minutes=20))
            assert any(r["incident_id"] == str(inc2_id) for r in attn["records"])
            assert (await source_inventory(s, "t-d", 10))["sources"] == []
            rep = await activity_report(s, "t-d", "24h")
            assert rep["counts"]["incidents_created"] >= 2
            with pytest.raises(ValueError):
                await audit_page(s, "t-d", "bad", "24h", 10)
            with pytest.raises(ValueError):
                await attention_page(s, "t-d", 99)
            with pytest.raises(ValueError):
                await source_inventory(s, "t-d", 99)
            with pytest.raises(ValueError):
                await activity_report(s, "t-d", "999d")

            # project_coordination closed_unmet branch
            closed_inc = type("FakeInc", (), {"created_at": now - timedelta(hours=1), "phase_entered_at": now, "status_projection": "FAILED"})()
            fake_row = type("FakeRow", (), {"revision": 1, "severity": "SEV1", "owner_team": "sre", "ack_target_minutes": 10, "resolve_target_minutes": 20, "acknowledged_at": None})()
            assert project_coordination(fake_row, closed_inc, now)["ack_target"]["state"] == "CLOSED_UNMET"

        # Effect reconciliation legacy / conflict branches
        permit = Permit(tenant_id="t-d", target_id="svc-d", incident_id=inc_id, action_digest="c" * 64, fence=1, expected_version=1, expires_at=now + timedelta(minutes=10))
        eff_id = await prepare_receipt(sessions, permit)
        # Reconcile while PREPARED and adapter reports contradictory non-None -> NEEDS_REVIEW
        bad_adapter = AsyncMock()
        bad_adapter.query_effect = AsyncMock(side_effect=EffectIdentityConflict("mismatch"))
        assert await reconcile_effect(sessions, bad_adapter, eff_id) == "NEEDS_REVIEW"

        # Prepare another receipt whose permit_digest is corrupted legacy -> VERIFIED returns NEEDS_REVIEW
        permit2 = Permit(tenant_id="t-d", target_id="svc-d", incident_id=inc2_id, action_digest="d" * 64, fence=1, expected_version=1, expires_at=now + timedelta(minutes=10))
        eff2_id = await prepare_receipt(sessions, permit2)
        async with sessions() as s:
            r2 = await s.get(EffectReceipt, eff2_id)
            r2.permit_digest = "legacy"
            r2.state = "SENT"
            await s.commit()
        assert await reconcile_effect(sessions, SimulatorAdapter(sessions), eff2_id) == "NEEDS_REVIEW"

        # Smoke manifest/trials error paths
        async with sessions() as s:
            with pytest.raises(smoke.EvaluationConflict):
                await smoke.freeze(s, "t-d", uuid4())
    finally:
        await engine.dispose()
