"""Declared cadence is optional, bounded and never inferred from missing slots."""
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from backend.api import app
from backend.settings import Settings,get_settings

TOKEN="forecast-cadence-local"


@pytest.fixture
async def cadence_client()->AsyncIterator[AsyncClient]:
    app.dependency_overrides[get_settings]=lambda:Settings(
        database_url="sqlite+aiosqlite:///:memory:",local_token=TOKEN,environment="development",
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app),base_url="http://cadence-test") as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_settings,None)


async def test_default_and_explicit300_are_identical_and_hourly_labels_are_correct(cadence_client):
    headers={"X-Tenant-Id":"cadence-test","X-OpsBlaze-Token":TOKEN}
    payload={"values":[None if i%11==0 else float(i%24+20) for i in range(120)],
             "horizons":[1,3,6]}
    legacy=await cadence_client.post("/v1/security/forecast",headers=headers,json=payload)
    explicit=await cadence_client.post("/v1/security/forecast",headers=headers,json={**payload,"step_seconds":300})
    hour=await cadence_client.post("/v1/security/forecast",headers=headers,json={**payload,"step_seconds":3600})
    assert legacy.status_code==explicit.status_code==hour.status_code==200
    assert legacy.json()==explicit.json()
    a,b=legacy.json()["forecast"],hour.json()["forecast"]
    for h in (1,3,6):
        oldrow,newrow=a["horizons"][f"{300*h}s"],b["horizons"][f"{3600*h}s"]
        assert newrow=={**oldrow,"horizon_seconds":3600*h}
    assert {k:v for k,v in a.items() if k!="horizons"}=={k:v for k,v in b.items() if k!="horizons"}
    assert hour.json()["effect_authorized"] is False


@pytest.mark.parametrize("value", [True,1.0,"3600",None,0,-1,31622401,10**100])
async def test_invalid_declared_cadence_fails_closed(cadence_client,value):
    response=await cadence_client.post("/v1/security/forecast",headers={
        "X-Tenant-Id":"cadence-test","X-OpsBlaze-Token":TOKEN,
    },json={"values":[1.0]*60,"step_seconds":value})
    assert response.status_code==422


async def test_no_implicit_irregular_grid_or_timestamp_contract(cadence_client):
    response=await cadence_client.post("/v1/security/forecast",headers={
        "X-Tenant-Id":"cadence-test","X-OpsBlaze-Token":TOKEN,
    },json={"values":[1.0]*60,"step_seconds":3600,"timestamps":[1,2]})
    assert response.status_code==422


def test_openapi_documents_optional_strict_bounded_cadence():
    spec=app.openapi()["components"]["schemas"]["SecurityForecastRequest"]
    field=spec["properties"]["step_seconds"]
    assert field["type"]=="integer"
    assert field["minimum"]==1 and field["maximum"]==31622400
    assert field["default"]==300 and "step_seconds" not in spec["required"]
    assert "regular" in field["description"] and "null" in field["description"]
