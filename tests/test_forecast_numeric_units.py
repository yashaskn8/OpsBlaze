"""Public forecasts preserve physical units, bounds and nonzero residual error."""
import math

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api import app
from backend.security_forecasting import forecast_series
from backend.settings import Settings, get_settings


@pytest.mark.parametrize("values,bounds,side", [
    ([100.]*60, {"upper_bound":6e-7}, "upper"),
    ([-7.]*60, {"lower_bound":4e-7}, "lower"),
])
async def test_physical_bounds_survive_authenticated_json_serialization(values,bounds,side):
    token="unit-bound-forecast-test"
    app.dependency_overrides[get_settings]=lambda: Settings(
        database_url="sqlite+aiosqlite:///:memory:",local_token=token,environment="development"
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app),base_url="http://unit-test") as client:
            response=await client.post("/v1/security/forecast",headers={
                "X-Tenant-Id":"unit-test","X-OpsBlaze-Token":token,
            },json={"values":values,"horizons":[1],**bounds})
    finally:
        app.dependency_overrides.pop(get_settings,None)
    assert response.status_code==200
    row=response.json()["forecast"]["horizons"]["300s"]
    assert row["lower_90"]<=row["estimate"]<=row["upper_90"]
    if side=="upper":
        assert row["upper_90"]<=bounds["upper_bound"]
    else:
        assert row["lower_90"]>=bounds["lower_bound"]
    assert row["interval_width_90"]==row["upper_90"]-row["lower_90"]
    assert response.json()["effect_authorized"] is False


@pytest.mark.parametrize("unit", [1e-11,1e-200,1e-300])
def test_tiny_nonzero_metric_remains_nonzero(unit):
    report=forecast_series([unit*(-1)**i for i in range(120)],horizons=(1,),lower_bound=None)
    row=report["horizons"]["300s"]
    assert math.isfinite(row["backtest_rmse"])
    assert row["backtest_rmse"]>=row["backtest_mae"]>0
    assert row["upper_90"]>row["lower_90"]
    assert row["interval_width_90"]==row["upper_90"]-row["lower_90"]
    assert report["candidate_h1_mae"]["persistence"]>0


def test_width_equals_reported_endpoints_at_non_decimal_bounds():
    row=forecast_series([i/17 for i in range(95)],lower_bound=0.0000301,upper_bound=5.123456789,
                        horizons=(3,))["horizons"]["900s"]
    assert row["interval_width_90"]==row["upper_90"]-row["lower_90"]
