"""HTTP adapter contract controls on disposable local fixtures.

The recording plane never invokes analytical workers or external systems. This
tests typed request admission, exact argument forwarding, and exception mapping;
it claims neither runtime model accuracy nor actual native worker saturation.
"""
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.agent_execution_budget import (
    AgentBudgetExceeded,
    AgentCapacityExceeded,
    AgentSuspendedError,
)
from backend.agentic_defense import AgentTrustViolation
from backend.database import get_session
from backend.routers import security as routes
from backend.settings import Settings, get_settings

END = datetime(2026, 12, 20, 12, tzinfo=UTC)
TENANT = "router-input-lab"
TOKEN = "router-input-test-token"
HEADERS = {"X-Tenant-Id": TENANT, "X-OpsBlaze-Token": TOKEN}
PATHS = ("investigate", "investigations/durable", "omega-x/investigate")


def event():
    return {
        "version": 2, "tenant": TENANT, "source": "sensor", "event_id": "metric-1",
        "asset": "checkout", "kind": "metric", "action": "degradation",
        "outcome": "failure", "observed": (END-timedelta(seconds=30)).isoformat(),
    }


def payload(path, **changes):
    data = {"events":[event()], "as_of":END.isoformat()}
    if path == "investigations/durable":
        data["idempotency_key"] = "router-input-local"
    return data | changes


class RecordingPlane:
    def __init__(self, records):
        self.records = records
        self.error = None

    def _record(self, role, **params):
        self.records.append((role,params))
        if self.error is not None:
            raise self.error
        return {"effect_authorized":False,"promotion_eligible":False,"mode":"adapter_contract"}

    def investigate(self, **params):
        return self._record("core",**params)

    def investigate_omega_x(self, **params):
        return self._record("extended",**params)


@pytest.fixture
async def lab(monkeypatch, sessions_fixture):
    app = FastAPI()
    routes.register_security_routes(app)
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        local_token=TOKEN,
        environment="development",
    )
    records = []
    plane = RecordingPlane(records)
    monkeypatch.setattr(routes, "AgenticDefenseControlPlane", lambda: plane)
    plane.route_sessions = []

    async def local_auth_session():
        async with sessions_fixture() as session:
            yield session

    def route_session_maker():
        plane.route_sessions.append(1)
        return sessions_fixture

    # Replace only the database dependency, not authentication/role checks.
    # Every session is on the disposable fixture; no configured DB is contacted.
    app.dependency_overrides[get_session] = local_auth_session
    monkeypatch.setattr(routes, "get_session_maker", route_session_maker)

    async def durable(session, **params):
        # Real disposable transaction; no investigation state, model evaluation
        # or effect is performed by the recording adapter.
        return plane._record("durable", **params)

    monkeypatch.setattr(routes, "run_durable_investigation", durable)
    async with AsyncClient(
        transport=ASGITransport(app=app,raise_app_exceptions=False),base_url="http://local",
    ) as client:
        yield client,plane,records


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("note", [
    {"source":"s"*129,"text":"bounded ordinary message"},
    {"source":"collector","text":"x"*16385},
])
async def test_note_bounds_fail_before_adapter_or_durable_transaction(lab,path,note):
    client,plane,records=lab
    response=await client.post(f"/v1/security/{path}",headers=HEADERS,
                               json=payload(path,untrusted_notes=[note]))
    assert not records and not plane.route_sessions
    assert response.status_code==422
    assert response.json()["detail"]=="invalid untrusted telemetry note"
    assert "x"*1024 not in response.text
    status=await client.get("/v1/security/omega-x/status",headers=HEADERS)
    assert status.status_code==200 and status.json()["recent_durable_investigations"]==[]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_exact_note_limits_and_defaults_forward_identical_typed_evidence(lab,path):
    client,_,records=lab
    note_text="a"*16384
    notes=[{"source":"s"*128,"text":note_text},{"source":"","text":""}]
    response=await client.post(f"/v1/security/{path}",headers=HEADERS,
                               json=payload(path,untrusted_notes=notes))
    assert response.status_code==200
    assert response.json()=={"effect_authorized":False,"promotion_eligible":False,"mode":"adapter_contract"}
    role,params=records[0]
    assert role=={"investigate":"core","investigations/durable":"durable","omega-x/investigate":"extended"}[path]
    assert params.get("tenant",params.get("tenant_id"))==TENANT
    assert params["until"]==END and len(params["events"])==1
    receipt,empty=params["untrusted_notes"]
    assert receipt.source=="s"*128 and receipt.text==note_text
    assert receipt.content_sha256==hashlib.sha256(note_text.encode()).hexdigest()
    assert receipt.content_type=="telemetry_note"
    assert empty.source=="external" and empty.text==""


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", [-1,0,5,10,True,"1"])
async def test_invalid_criticality_never_reaches_recording_plane(lab,tier):
    client,_,records=lab
    response=await client.post("/v1/security/omega-x/investigate",headers=HEADERS,
                               json=payload("omega-x/investigate",asset_criticality={"checkout":tier}))
    assert response.status_code==422
    assert not records


@pytest.mark.asyncio
@pytest.mark.parametrize("freshness", [
    {"checked":True,"missing_or_stale_sources":[{"source":"sensor"}]},
    {"checked":True,"missing_or_stale_sources":"sensor"},
    {"checked":"true","missing_or_stale_sources":[]},
    {"checked":True,"missing_or_stale_sources":[""]},
])
async def test_invalid_freshness_does_not_reach_recording_plane(lab,freshness):
    client,_,records=lab
    response=await client.post("/v1/security/omega-x/investigate",headers=HEADERS,
                               json=payload("omega-x/investigate",freshness_report=freshness))
    assert response.status_code==422
    assert not records


@pytest.mark.asyncio
@pytest.mark.parametrize("tier,freshness", [
    (1,{"checked":True,"missing_or_stale_sources":["sensor"]}),
    (4,{"checked":False,"missing_or_stale_sources":[]}),
    (2,{}),
    (3,None),
])
async def test_valid_criticality_and_freshness_remain_identical_at_adapter(lab,tier,freshness):
    client,_,records=lab
    response=await client.post("/v1/security/omega-x/investigate",headers=HEADERS,
                               json=payload("omega-x/investigate",asset_criticality={"checkout":tier},
                                            freshness_report=freshness))
    assert response.status_code==200
    assert not response.json()["effect_authorized"]
    _,params=records[0]
    assert params["asset_criticality"]=={"checkout":tier}
    assert params["freshness_report"]==freshness


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ("investigate","omega-x/investigate"))
@pytest.mark.parametrize("error,status", [
    (AgentSuspendedError("fixture suspended"),423),
    (AgentTrustViolation("fixture trust denied"),403),
    (AgentCapacityExceeded("fixture typed capacity"),503),
    (AgentBudgetExceeded("fixture budget exhausted"),422),
])
async def test_typed_runtime_failure_maps_consistently_without_engine_execution(lab,path,error,status):
    client,plane,records=lab
    plane.error=error
    response=await client.post(f"/v1/security/{path}",headers=HEADERS,json=payload(path))
    assert len(records)==1
    assert response.status_code==status
    if status==503:
        assert response.json()["detail"]=="Analytical capacity unavailable; retry later"


@pytest.mark.asyncio
async def test_real_local_auth_gate_still_blocks_investigation_before_adapter(lab):
    client,_,records=lab
    body=payload("omega-x/investigate")
    for headers in ({},{"X-Tenant-Id":TENANT,"X-OpsBlaze-Token":"not-authorized"}):
        response=await client.post("/v1/security/omega-x/investigate",headers=headers,json=body)
        assert response.status_code in (401,403,422)
    assert not records
