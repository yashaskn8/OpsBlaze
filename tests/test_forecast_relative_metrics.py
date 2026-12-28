"""Metric reporting must not turn an undefined comparison into a tie."""
import asyncio
import json

import pytest

from backend.routers.security import SecurityForecastRequest, forecast_security_metric
from backend.security_forecasting import forecast_series


def test_zero_reference_loss_at_http_entry_point_is_not_a_tie_or_win():
    # Selection sees a ramp; subsequently the level stops. A stale trend then
    # misses, whereas the observed evaluation segment is exactly persistent.
    values = [float(t) for t in range(96)] + [95.0] * 24
    report = asyncio.run(
        forecast_security_metric(SecurityForecastRequest(values=values), tenant_id="local", _operator="local")
    )
    row = report["forecast"]["horizons"]["300s"]
    assert row["method_used"] == "holt_damped"
    assert row["backtest_mae"] > row["persistence_mae"] == 0
    assert row["mae_improvement_vs_persistence"] is None
    assert report["effect_authorized"] is False
    json.dumps(report, allow_nan=False)


def test_flat_series_has_zero_absolute_loss_and_undefined_relative_measures():
    row = forecast_series([3.0] * 100)["horizons"]["300s"]
    assert row["backtest_mae"] == row["persistence_mae"] == 0
    assert row["width_ratio_vs_persistence"] is None
    assert row["winkler_improvement_vs_persistence"] is None
    assert row["mae_improvement_vs_persistence"] is None


def test_relative_point_improvement_uses_nonzero_denominator_in_native_units():
    # Scale changes units, not the relative error of identical Holt forecasts.
    def report(scale):
        return forecast_series([scale * t for t in range(100)], horizons=(1,))["horizons"]["300s"]

    ordinary, small = report(1.0), report(1e-11)
    assert ordinary["method_used"] == small["method_used"] == "holt_damped"
    assert 0 < small["persistence_mae"] < 1e-9
    assert small["mae_improvement_vs_persistence"] == pytest.approx(
        ordinary["mae_improvement_vs_persistence"], abs=1e-4
    )
    assert small["width_ratio_vs_persistence"] == pytest.approx(
        ordinary["width_ratio_vs_persistence"], abs=1e-4
    )


def test_aggregate_preserves_undefined_rows_with_an_explicit_denominator(tmp_path, monkeypatch):
    from scripts import run_titan_rca_forecast_benchmarks as benchmark

    (tmp_path / "nab_series_dev.jsonl").write_text(
        json.dumps({"series_id": "flat", "values": [3.0] * 120}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(benchmark, "FROZEN", tmp_path)
    report = benchmark._eval_nab_forecasting()
    assert report["streams_evaluated"] == 1
    assert report["mean_h1_mae_improvement_vs_persistence"] is None
    assert report["worst_stream_by_h1_mae_improvement"] is None
    assert report["by_horizon"]["300s"]["relative_metric_support"] == {
        "width_ratio": 0, "winkler_imp": 0, "mae_imp": 0
    }
