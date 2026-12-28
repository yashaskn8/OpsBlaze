"""Direct calendar, feedback maturity and observable-only forecast contracts."""
from datetime import UTC, datetime, timedelta

import pytest

from backend import security_forecasting as fc


def test_time_grid_preserves_internal_and_trailing_missing_slots():
    grid, mask = fc._calendar_grid([None, None, 1.0, None, 7.0, None])
    assert grid == [1.0, 1.0, 7.0, 7.0]
    assert mask == [True, False, True, False]
    r = fc.forecast_series([float(i) for i in range(58)] + [None, None], horizons=(1,))
    assert r["observed_points"] == 58
    assert r["last_observation_age_steps"] == 2
    assert r["horizons"]["300s"]["causal_eval_samples"] == 20


def test_calibrator_never_reads_immature_horizon_outcomes(monkeypatch):
    # A zero predictor makes each signed residual identify its exact target index.
    radii_inputs = []
    radius = fc._Calibration.radius

    def audit(calibration):
        radii_inputs.append(tuple(calibration.residuals))
        return radius(calibration)

    monkeypatch.setattr(fc._Calibration, "radius", audit)
    grid = list(map(float, range(80)))
    observed = [t not in {28, 44, 55, 67} for t in range(80)]
    result = fc._rolling_origin_backtest(grid, observed, lambda _, h: 0.0, horizon=6, start=16, split=42)
    assert result is not None
    eval_origins = [t for t in range(42, 75) if observed[t + 5]]
    assert len(radii_inputs) == len(eval_origins) + 1   # plus final forecast issue
    for t, history in zip(eval_origins, radii_inputs[:-1], strict=True):
        assert list(history) == [i for i in range(21, t) if observed[i]]
    assert list(radii_inputs[-1]) == [i for i in range(21, 80) if observed[i]]
    assert result["selection_samples"] == 20
    assert result["eval_samples"] == len(eval_origins)
    assert result["embargoed_origins"] == 4


def test_no_scored_target_abstains_rather_than_reusing_selection_errors():
    r = fc.forecast_series(list(map(float, range(24))), horizons=(6,))
    assert r["state"] == "insufficient_data"
    assert r["unscored_horizons"] == [6]
    assert r["horizons"] == {}


@pytest.mark.parametrize(("values", "bounds", "edge"), [
    ([100.] * 60, {"upper_bound": 1.}, 1.), ([-7.] * 60, {"lower_bound": 0.}, 0.),
])
def test_estimate_and_both_interval_endpoints_respect_bounds(values, bounds, edge):
    result = fc.forecast_series(values, **bounds)["horizons"]["300s"]
    assert result["estimate"] == edge
    assert result["lower_90"] <= result["estimate"] <= result["upper_90"]
    if "upper_bound" in bounds:
        assert result["upper_90"] == bounds["upper_bound"]
    else:
        assert result["lower_90"] == bounds["lower_bound"]
    assert result["interval_width_90"] == result["upper_90"] - result["lower_90"]
    assert result["empirical_coverage_90"] == 0.0


@pytest.mark.parametrize("kwargs", [{"lower_bound": 2., "upper_bound": 1.}, {"upper_bound": float("inf")},
                                    {"horizons": ()}, {"seasonal_period": 0}])
def test_invalid_forecast_configuration_rejected(kwargs):
    with pytest.raises(ValueError):
        fc.forecast_series([1.] * 70, **kwargs)


def test_long_seasonal_period_cannot_consume_future_or_absent_history():
    result = fc.forecast_series([float(i % 24) for i in range(60)], seasonal_period=24)
    assert result["state"] == "empirical"
    assert "seasonal_trend" not in result["candidate_h1_mae"]


def test_predictive_role_cites_only_admitted_observations_and_abstains_without_empirical_forecast():
    from backend.collaborative_intelligence import forecast_observable_escalation
    from backend.security_ingest import SecurityEventV2

    end = datetime(2026, 1, 1, tzinfo=UTC)

    def event(name, observed, tenant="fixture"):
        return SecurityEventV2(version=2, tenant=tenant, source="metrics", event_id=name, asset="api",
                               kind="metric", observed=observed, action="recovery", outcome="success")

    current = event("current", end - timedelta(minutes=2))
    stale = event("stale", end - timedelta(days=1))
    future = event("future", end + timedelta(hours=1))
    args = {"tenant": "fixture", "until": end, "investigation_id": "test-forecast"}
    _, agent = forecast_observable_escalation(events=[stale, current, future], **args)
    assert agent.execution_status == "abstained"
    assert agent.input_evidence_refs == ("event:metrics:current",)
    with pytest.raises(ValueError, match="cross-tenant"):
        forecast_observable_escalation(events=[event("other", current.observed, tenant="other")], **args)


def test_distinct_valid_source_asset_pairs_remain_distinct_in_role_results():
    from backend.collaborative_intelligence import forecast_observable_escalation
    from backend.security_ingest import SecurityEventV2

    end = datetime(2026, 1, 1, tzinfo=UTC)
    pairs = [("east:api", "load"), ("east", "api:load"), ("plain", "metric")]
    events = [SecurityEventV2(version=2, tenant="lab", asset=a, source=s, event_id=f"sample-{i}",
                              kind="metric", observed=end - timedelta(minutes=1),
                              action="recovery", outcome="success")
              for i, (a, s) in enumerate(pairs)]
    series, out = forecast_observable_escalation(
        tenant="lab", until=end, investigation_id="series-identity", events=events)
    assert len(series) == len(pairs)
    assert "plain:metric" in series
    assert {(item["asset"], item["source"]) for item in series.values()} == set(pairs)
    assert out.observations[0]["series_evaluated"] == len(pairs)


@pytest.mark.parametrize("values,kwargs", [
    ([1e308, -1e308] * 35, {}), ([10**401] * 80, {}), ([True] * 50, {}),
    ([0.0] * (fc.MAX_FORECAST_SLOTS + 1), {}), ([0.0] * 40, {"lower_bound": False}),
    ([0.0] * 40, {"horizons": (25,)}), ([0.0] * 40, {"horizons": (1,) * 25}),
])
def test_direct_workload_and_numeric_contract_rejects_before_overflow(values, kwargs):
    with pytest.raises(ValueError):
        fc.forecast_series(values, **kwargs)


def test_admitted_extreme_operational_forecast_is_json_finite():
    import json
    for magnitude in (0.0, 1e-300, 1.0, fc.MAX_FORECAST_ABS):
        report = fc.forecast_series([magnitude * (-1)**i for i in range(120)], lower_bound=None)
        assert report["state"] == "empirical"
        json.dumps(report, allow_nan=False)
