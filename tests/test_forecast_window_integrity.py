"""Integrity controls for the bounded direct forecaster; these are not accuracy tests."""
import math

import pytest

from backend.evaluation.direct_forecast_guard import (
    _origin_context,
    forecast_guarded_direct,
)


def test_normalization_uses_only_current_window_even_after_large_excursion():
    # The permitted input dynamic range is wider than the float mantissa.
    # Evicted changes cannot keep affecting the rolling scale.
    suffix = [0.0, 1.0] * 60
    series = [1e20, 0.0, *suffix]
    rows = _origin_context(series, None, None)
    for origin, _, scale, _, _ in rows:
        if origin >= 27:
            assert scale == 1.0


@pytest.mark.parametrize("interval_mode", ["asymmetric_empirical", "symmetric_conformal"])
def test_evicted_prefix_cannot_change_issued_forecast_or_interval(interval_mode):
    # Entire retained replay, exact seasonal lag lookback, and local slope
    # window are identical. This applies to the public research entry point.
    suffix = [math.sin(i / 7) + math.cos(i / 13) for i in range(1100)]
    common = {"horizons": (1, 6), "interval_mode": interval_mode}
    assert forecast_guarded_direct([1e20, 0.0, *suffix], **common) == forecast_guarded_direct(
        [0.0, 0.0, *suffix], **common
    )


def test_oversized_interval_inflation_is_a_validation_error():
    with pytest.raises(ValueError, match="inflation"):
        forecast_guarded_direct([1.0] * 48, interval_inflate=10**400)


def test_irregular_origin_gaps_and_same_count_match_scalar_ridge_oracle():
    import numpy as np

    from backend.evaluation.direct_forecast_guard import _DIM, _ridge_path

    rng = np.random.default_rng(901)
    origins = np.cumsum(rng.integers(1, 5, size=380))
    horizon = 24
    features = rng.normal(size=(len(origins), _DIM))
    response = rng.normal(size=len(origins))
    response[::5] = np.nan
    response[80:102] = np.nan
    got = _ridge_path(features, origins, horizon, response)
    for row, prediction in enumerate(got):
        eligible = np.flatnonzero(
            (origins + horizon <= origins[row]) & np.isfinite(response)
        )[-144:]
        if len(eligible) < 20:
            assert prediction is None
            continue
        design = features[eligible]
        weights = np.linalg.solve(
            design.T @ design + 2.0 * np.eye(_DIM), design.T @ response[eligible]
        )
        assert prediction == pytest.approx(np.clip(features[row] @ weights, -6, 6), abs=1e-11)
