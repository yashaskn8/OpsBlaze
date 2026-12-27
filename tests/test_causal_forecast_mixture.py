from math import isfinite

import pytest

from backend.evaluation.causal_forecast_mixture import forecast_mixture, _ExpertState


def test_horizon_delayed_error_update_never_accesses_unmatured_truth():
    state = _ExpertState()
    state.pending.append((3, (0.0, 0.0, 0.0, 0.0), 0.0, 1.0))
    state.mature(3, [1.0, 2.0, 3.0])
    assert state.n == 0 and len(state.pending) == 1
    state.mature(4, [1.0, 2.0, 3.0, 4.0])
    assert list(state.standardized_errors) == [4.0]


def test_gaps_age_abstention_short_history_and_interval_support():
    assert forecast_mixture([0.0] * 10 + [None] * 7)[1]["estimate"] is None
    x = forecast_mixture([0.0] * 18)
    assert x[1]["estimate"] == 0
    assert x[1]["calibration_samples"] == 12
    assert x[1]["lower"] is not None
    assert x[6]["estimate"] == 0 and x[6]["lower"] is None
    assert forecast_mixture([None] * 3)[1]["estimate"] is None


def test_point_interval_bounds_and_determinism_at_large_finite_input():
    values = [1e99 if i % 23 else None for i in range(120)]
    report = forecast_mixture(values, lower=0.0, upper=1e100)
    assert report == forecast_mixture(values, lower=0.0, upper=1e100)
    for r in report.values():
        lo, p, hi = r["lower"], r["estimate"], r["upper"]
        assert all(isfinite(x) for x in (lo, p, hi))
        assert 0 <= lo <= p <= hi <= 1e100


@pytest.mark.parametrize("series", [[True], [float("inf")], [10**401], [0.0] * 4097])
def test_invalid_or_unbounded_series_rejected(series):
    with pytest.raises(ValueError):
        forecast_mixture(series)


def test_missing_target_is_neither_error_nor_calibration_evidence():
    state = _ExpertState()
    state.pending.append((1, (0.0, 0.0, 0.0, 0.0), 0.0, 1.0))
    state.mature(2, [2.0, None])
    assert state.n == 0 and len(state.standardized_errors) == 0


def test_flat_to_variable_regime_does_not_create_unbounded_relative_scale_artefact():
    # A finite, general flat-to-variable shift previously produced a
    # 6-step interval 4e10 wide despite all observed values <=1.
    series = (
        [0.0] * 80
        + [1.0, 0.0, 1.0]
        + [0.2, 0.3, 0.1, 0.5, 0.2, 0.4, 0.5, 0.7, 0.4, 0.1] * 3
        + [0.2, 0.3, 0.4, 0.1]
    )
    result = forecast_mixture(series, lower=0.0)
    for row in result.values():
        assert row["lower"] <= row["estimate"] <= row["upper"]
        assert row["upper"] - row["lower"] < 10.0
