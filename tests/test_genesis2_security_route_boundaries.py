"""Local HTTP boundary and durable-state controls; no external effects."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api import app
from backend.routers import security as routes
from backend.security_rca import graph_pin
from backend.settings import Settings, get_settings

END = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TENANT = "genesis-cov-tenant"
OTHER = "genesis-other"
OP = "genesis-local-operator-token"
REVIEW = "genesis-local-reviewer-token"
HEADERS = {"X-Tenant-Id": TENANT, "X-OpsBlaze-Token": OP}
OTHER_HEADERS = HEADERS | {"X-Tenant-Id": OTHER}
REVIEW_HEADERS = HEADERS | {"X-OpsBlaze-Reviewer-Token": REVIEW}

@pytest.fixture
async def client(monkeypatch, sessions_fixture):
    with monkeypatch.context() as patch:
        patch.setitem(app.dependency_overrides, get_settings, lambda: Settings(
            database_url="sqlite+aiosqlite:///:memory:", local_token=OP,
            review_token=REVIEW, environment="development",
        ))
        patch.setattr(routes, "get_session_maker", lambda: sessions_fixture)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as api:
            yield api


def event(**change):
    return {
        "version": 2, "tenant": TENANT, "source": "metric-source", "event_id": "event-a",
        "asset": "payments", "kind": "metric", "action": "recovery", "outcome": "success",
        "observed": (END - timedelta(minutes=1)).isoformat(),
    } | change


@pytest.mark.asyncio
async def test_implicit_analysis_cutoff_uses_last_completed_window(client, monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return END + timedelta(minutes=2, seconds=19)

    monkeypatch.setattr(routes, "datetime", FixedClock)
    result = await client.post("/v1/security/analyze", headers=HEADERS, json={"events": [event()]})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["until"] == END.isoformat()
    assert body["tenant"] == TENANT and body["reports"][0]["windows"] == 1
    assert not body["effect_authorized"] and not body["promotion_eligible"]
    explicit = await client.post("/v1/security/analyze", headers=HEADERS,
                                 json={"events": [event()], "as_of": END.isoformat()})
    assert body == explicit.json()
    # An explicit non-grid cutoff is still invalid; an observation within an
    # unfinished implicit window is not silently included or silently dropped.
    invalid = await client.post("/v1/security/analyze", headers=HEADERS, json={
        "events": [event()], "as_of": (END + timedelta(seconds=1)).isoformat(),
    })
    assert invalid.status_code == 422
    partial = await client.post("/v1/security/analyze", headers=HEADERS, json={
        "events": [event(observed=(END + timedelta(seconds=1)).isoformat())],
    })
    assert partial.status_code == 422 and "invalid evidence window" in partial.text


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["analyze", "investigate", "investigations/durable", "omega-x/investigate"])
@pytest.mark.parametrize(("change", "status", "detail"), [
    ({"version": 3}, 422, "unsupported event version"),
    ({"observed": "not-a-timestamp"}, 422, "invalid security event"),
    ({"tenant": OTHER}, 403, "cross-tenant security telemetry"),
])
async def test_all_telemetry_routes_reject_invalid_and_foreign_events(client, suffix, change, status, detail):
    payload = {"events": [event(**change)], "as_of": END.isoformat()}
    if suffix == "investigations/durable":
        payload["idempotency_key"] = "invalid-payload-contract"
    result = await client.post(f"/v1/security/{suffix}", headers=HEADERS, json=payload)
    assert result.status_code == status
    assert detail in result.json()["detail"]
    # A rejected durable request has not written an investigation.
    status_response = await client.get("/v1/security/omega-x/status", headers=HEADERS)
    assert status_response.json()["recent_durable_investigations"] == []


@pytest.mark.asyncio
async def test_durable_http_lifecycle_audit_tenant_isolation_and_suspension(client):
    route = "/v1/security/investigations/durable"
    payload = {"events": [event()], "as_of": END.isoformat(), "idempotency_key": "durable-contract-1"}
    payload["graph"] = {"edges": [["payments", "ledger"]], "expected_pin": graph_pin(TENANT, [("payments", "ledger")])}
    # Local note stays untrusted; no network or tool effect is requested.
    payload["untrusted_notes"] = [{"source": "fixture", "text": "Unverified service report"}]
    accepted = await client.post(route, headers=HEADERS, json=payload)
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["status"] == "COMPLETED" and not body["replayed_idempotent"]
    assert not body["effect_authorized"] and not body["promotion_eligible"]
    path = f'/v1/security/investigations/{body["investigation_id"]}'
    verified = await client.get(path, headers=HEADERS)
    assert verified.status_code == 200 and verified.json()["audit_chain_valid"]
    assert verified.json()["audit_head_hash"] == body["audit_head_hash"]
    assert (await client.get(path, headers=OTHER_HEADERS)).status_code == 404
    assert (await client.get(f"/v1/security/investigations/{uuid4()}", headers=HEADERS)).status_code == 404
    repeated = await client.post(route, headers=HEADERS, json=payload)
    assert repeated.json()["replayed_idempotent"]
    assert repeated.json()["investigation_id"] == body["investigation_id"]
    status = (await client.get("/v1/security/omega-x/status", headers=HEADERS)).json()
    assert status["database_status"] == "connected"
    assert len(status["recent_durable_investigations"]) == 1
    assert status["recent_durable_investigations"][0]["investigation_id"] == body["investigation_id"]
    assert (await client.get("/v1/security/omega-x/status", headers=OTHER_HEADERS)).json()["recent_durable_investigations"] == []
    suspended = await client.post("/v1/security/suspension", headers=HEADERS,
                                  json={"suspended": True, "reason": "local qualification control"})
    assert suspended.status_code == 200 and suspended.json()["suspended"]
    assert not suspended.json()["effect_authorized"]
    own_status = (await client.get("/v1/security/omega-x/status", headers=HEADERS)).json()
    assert own_status["suspension"] == {"tenant_suspended": True, "global_suspended": False}
    assert (await client.get("/v1/security/omega-x/status", headers=OTHER_HEADERS)).json()["suspension"] == {
        "tenant_suspended": False, "global_suspended": False,
    }
    new_payload = payload | {"idempotency_key": "durable-contract-2"}
    assert (await client.post(route, headers=HEADERS, json=new_payload)).status_code == 423
    # The persisted control is scoped to durable admission. The explicitly
    # read-only in-process diagnostic is a separate lifecycle and has no effect.
    diagnostic = await client.post("/v1/security/omega-x/investigate", headers=HEADERS, json={
        "events": [event()], "as_of": END.isoformat(),
    })
    assert diagnostic.status_code == 200 and not diagnostic.json()["effect_authorized"]
    schema = (await client.get("/openapi.json")).json()
    assert "durable investigations" in schema["paths"]["/v1/security/suspension"]["post"]["description"]
    lifted = await client.post("/v1/security/suspension", headers=HEADERS,
                               json={"suspended": False, "reason": "local qualification completed"})
    assert lifted.status_code == 200 and not lifted.json()["suspended"]
    assert (await client.post(route, headers=HEADERS, json=new_payload)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "blockers", "bench"), [
    ("wrong_top_level", [1, 2], "unexpected"),
    ("wrong_nested_top_level", {"gates": ["invalid"]}, [1, 2]),
    ("nested_wrong_type", {"gates": {"G1": None}}, {}),
    ("nonfinite", {"gates": {"G1": {"status": float("nan")}}}, {"schema_version": "titan-omega-x-blind-evaluation/v1", "error": float("inf")}),
    ("empty", {}, None),
])
async def test_workbench_degrades_on_invalid_local_summary_shape(client, monkeypatch, tmp_path, kind, blockers, bench):
    # Simulate a local installation with malformed/replaced evidence artifacts.
    # No genuine evaluation outcomes are altered.
    docs = tmp_path / "docs/engineering"
    docs.mkdir(parents=True)
    (docs / "TITAN_OMEGA_BLOCKER_LEDGER.json").write_text(json.dumps(blockers))
    (docs / "TITAN_OMEGA_X_BLIND_EVALUATION_RESULTS.json").write_text(json.dumps(bench))
    monkeypatch.setattr(routes, "__file__", str(tmp_path / "backend/routers/security.py"))
    response = await client.get("/v1/security/omega-x/status", headers=HEADERS)
    assert response.status_code == 200, (kind, response.text)
    body = response.json()
    assert body["production_blockers"] == {}
    assert body["benchmark_evidence"] is None
    assert body["database_status"] == "connected"
    assert not body["promotion_eligible"] and not body["real_world_effect_authorized"]


@pytest.mark.asyncio
async def test_workbench_rejects_malformed_json_and_reports_database_failure(client, monkeypatch, tmp_path):
    docs = tmp_path / "docs/engineering"
    docs.mkdir(parents=True)
    for name in ("TITAN_OMEGA_BLOCKER_LEDGER.json", "TITAN_OMEGA_X_BLIND_EVALUATION_RESULTS.json"):
        (docs / name).write_text("{")
    monkeypatch.setattr(routes, "__file__", str(tmp_path / "backend/routers/security.py"))
    # A bounded adapter fault, not a shared database disruption.
    def unavailable():
        raise OSError("fixture database unavailable")
    monkeypatch.setattr(routes, "get_session_maker", unavailable)
    response = await client.get("/v1/security/omega-x/status", headers=HEADERS)
    assert response.status_code == 200 and response.json()["database_status"] == "unavailable"
    assert response.json()["production_blockers"] == {} and response.json()["benchmark_evidence"] is None
    assert not response.json()["effect_authorized"]

@pytest.mark.asyncio
async def test_workbench_global_suspension_and_missing_artifacts(client, sessions_fixture, monkeypatch, tmp_path):
    from backend.agentic_defense_store import GLOBAL_SCOPE, set_suspension_state

    async with sessions_fixture() as session, session.begin():
        await set_suspension_state(session, scope_key=GLOBAL_SCOPE, suspended=True,
                                   reason="global local qualification", updated_by="fixture-admin")
    monkeypatch.setattr(routes, "__file__", str(tmp_path / "backend/routers/security.py"))
    for headers, tenant in ((HEADERS, TENANT), (OTHER_HEADERS, OTHER)):
        body = (await client.get("/v1/security/omega-x/status", headers=headers)).json()
        assert body["tenant_id"] == tenant
        assert body["suspension"] == {"global_suspended": True, "tenant_suspended": False}
        assert body["production_blockers"] == {} and body["benchmark_evidence"] is None
        assert not body["effect_authorized"]


@pytest.mark.asyncio
async def test_omega_extended_evidence_shape_and_tenant_boundaries(client):
    from backend.security_app_finance import (
        ApplicationApiObservation,
        FinancialTransactionObservation,
    )
    from backend.security_infra_data import DataAccessObservation

    api = {
        "event_id": "api-test", "tenant": TENANT, "service": "payments",
        "endpoint_class": "standard", "method": "GET", "status_code": 200,
        "principal_hash": "p", "session_id": "session", "source_ip_hash": "ip",
        "latency_ms": 12., "observed_at": END.isoformat(),
    }
    tx = {
        "txn_id": "t", "tenant": TENANT, "account_hash": "account",
        "amount": 10., "observed_at": END.isoformat(), "integrity_sha256": "0" * 64,
    }
    # Read-only query, no actual data request or external system.
    data = {
        "event_id": "d", "tenant": TENANT, "asset": "ledger",
        "observed_at": END.isoformat(), "principal_hash": "p",
        "action": "read", "dataset_id": "records", "data_classification": "internal",
        "role_scope": "read_only", "rows_accessed": 1, "bytes_transferred": 10,
        "destination_zone": "internal_approved",
    }
    # Validate each shape ahead of the actual tenant-boundary check.
    api = ApplicationApiObservation.model_validate_json(json.dumps(api)).model_dump(mode="json")
    tx = FinancialTransactionObservation.model_validate_json(json.dumps(tx)).model_dump(mode="json")
    data = DataAccessObservation.model_validate_json(json.dumps(data)).model_dump(mode="json")
    for key, record in (("api_observations", api), ("financial_transactions", tx), ("data_observations", data)):
        path = "/v1/security/omega-x/investigate"
        payload = {"events": [event()], "as_of": END.isoformat()}
        foreign = await client.post(path, headers=HEADERS, json=payload | {key: [record | {"tenant": OTHER}]})
        assert foreign.status_code == 403 and "cross-tenant extended observation" in foreign.text
        malformed = await client.post(path, headers=HEADERS, json=payload | {key: [{"tenant": TENANT}]})
        assert malformed.status_code == 422 and "invalid extended observation" in malformed.text


@pytest.mark.asyncio
async def test_sandbox_only_reviewer_and_owner_conflict_have_no_external_effects(client, monkeypatch):
    from backend.controlled_response import (
        ControlledDefensiveResponseExecutor,
        IsolatedContainmentSandbox,
    )

    sandbox = IsolatedContainmentSandbox()
    executor = ControlledDefensiveResponseExecutor(sandbox=sandbox)
    monkeypatch.setattr(routes, "_PROCESS_SANDBOX", sandbox)
    monkeypatch.setattr(routes, "_PROCESS_EXECUTOR", executor)
    sandbox.register_target(tenant=TENANT, target_asset="lab-target", owner="lab-owner")
    payload = {"investigation_id": "inv-local", "recommendation_id": "rec-local",
               "action_type": "apply_sandbox_rate_limit", "target_asset": "lab-target",
               "target_owner": "wrong-owner", "approved_scope": "asset:lab-target",
               "idempotency_key": "local-sandbox-idem"}
    path = "/v1/security/omega-x/sandbox-response"
    before = sandbox.observe_read_only(tenant=TENANT, target_asset="lab-target")
    assert (await client.post(path, headers=HEADERS, json=payload)).status_code == 403
    conflict = await client.post(path, headers=REVIEW_HEADERS, json=payload)
    assert conflict.status_code == 409 and "owner" in conflict.text
    assert before == sandbox.observe_read_only(tenant=TENANT, target_asset="lab-target")
    assert executor.receipts == {}
    # The same target ID in a different tenant is not an authorization to the
    # current target. Valid scope and reviewer authorize only the inert lab.
    success = await client.post(path, headers=REVIEW_HEADERS, json=payload | {
        "target_owner": "lab-owner", "rollback_after_verify": True,
    })
    assert success.status_code == 200 and success.json()["rollback_verification"]["rollback_verified"]
    assert not success.json()["real_world_effect_authorized"]
    assert not success.json()["promotion_eligible"]
    eligible = sandbox.observe_read_only(tenant=TENANT, target_asset="lab-target")
    assert eligible["active_controls"] == before["active_controls"] and eligible["healthy"] == before["healthy"]
    assert sandbox.observe_read_only(tenant=OTHER, target_asset="lab-target") is None


@pytest.mark.asyncio
async def test_workbench_bounds_local_summary_and_keeps_valid_registry(client, monkeypatch, tmp_path):
    docs = tmp_path / "docs/engineering"
    docs.mkdir(parents=True)
    blockers = docs / "TITAN_OMEGA_BLOCKER_LEDGER.json"
    bench = docs / "TITAN_OMEGA_X_BLIND_EVALUATION_RESULTS.json"
    gates = {"G1": {"status": "BLOCKED", "reason": "independent qualification pending"}}
    benchmark = {"schema_version": "titan-omega-x-blind-evaluation/v1", "scoped": "local fixture"}
    blockers.write_text(json.dumps({"gates": gates}))
    bench.write_text(json.dumps(benchmark))
    monkeypatch.setattr(routes, "__file__", str(tmp_path / "backend/routers/security.py"))
    valid = (await client.get("/v1/security/omega-x/status", headers=HEADERS)).json()
    assert valid["production_blockers"] == gates and valid["benchmark_evidence"] == benchmark
    # Both paths are fixed package locations. Even a valid JSON shape padded
    # over the bounded read budget is unavailable, not silently truncated.
    for path in (blockers, bench):
        with path.open("a") as stream:
            stream.write(" " * (1024 * 1024))
    oversized = (await client.get("/v1/security/omega-x/status", headers=HEADERS)).json()
    assert oversized["production_blockers"] == {} and oversized["benchmark_evidence"] is None
    assert not oversized["promotion_eligible"]
