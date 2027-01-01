"""Finite sensor magnitude must not manufacture missing values or NaN summaries."""

import numpy as np
import pytest
from backend.investigator.temporal_latent import (
    _robust_standardize_masked,
    discover_multilag_edges,
)


def _prior_ordinary(x):
    out = x.copy()
    for j in range(x.shape[1]):
        ok = np.isfinite(x[:, j])
        v = x[ok, j]
        if not np.any(ok):
            out[:, j] = np.nan
            continue
        med = float(np.median(v))
        mad = float(np.median(np.abs(v - med))) * 1.4826
        sd = float(np.std(v))
        scale = max(min(sd, 1.4 * mad) if mad > 1.0e-6 else sd, 1.0e-6)
        out[ok, j] = np.clip((v - med) / scale, -4.5, 4.5)
        out[~ok, j] = np.nan
    return out


def test_extreme_finite_constant_and_alternating_sensor_remain_finite():
    x = np.column_stack([np.full(160, 1.1e308), np.tile([-0.9e308, 0.9e308], 80)])
    with np.errstate(over="raise", invalid="raise"):
        z, m = _robust_standardize_masked(x)
    assert m == 0 and np.isfinite(z).all()
    np.testing.assert_array_equal(z[:, 0], np.zeros(len(x)))
    np.testing.assert_allclose(z[:, 1], np.tile([-1.0, 1.0], 80), atol=1e-14)
    r = discover_multilag_edges(x, max_lag=3)
    assert np.isfinite(r.auto_max)
    assert all(np.isfinite(v) for _, v in r.lag_bic_curve)


@pytest.mark.parametrize("magnitude", [1.0e160, 1.0e200, 1.0e300])
def test_scaled_finite_telemetry_preserves_relative_signal_and_missingness(magnitude):
    rng = np.random.default_rng(447)
    x = rng.uniform(-1, 1, size=(420, 4))
    x[2:, 1] += 0.85 * x[:-2, 0]
    x[::31, 3] = np.nan
    expected, count = _robust_standardize_masked(x)
    with np.errstate(over="raise", invalid="raise"):
        actual, masked = _robust_standardize_masked(x * magnitude)
    assert masked == count
    np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected))
    np.testing.assert_allclose(actual, expected, atol=1.0e-12, equal_nan=True)


def test_ordinary_sensor_path_is_bitwise_unchanged_including_floor_and_missing():
    rng = np.random.default_rng(841)
    x = rng.normal(size=(720, 5))
    x[:, 3] *= 1.0e-9
    x[:, 4] = np.nan
    x[::11, 1] = np.inf
    expected = _prior_ordinary(x)
    actual, masked = _robust_standardize_masked(x)
    np.testing.assert_array_equal(actual, expected)
    assert masked == len(x)


def test_large_finite_delayed_signal_preserves_actual_temporal_graph():
    rng = np.random.default_rng(55832)
    x = rng.uniform(-1.0, 1.0, size=(520, 4))
    x[2:, 1] += 0.91 * x[:-2, 0]
    a = discover_multilag_edges(x)
    b = discover_multilag_edges(x * 1.0e200)
    assert a.edge_lags == b.edge_lags
    assert a.lagged_edges == b.lagged_edges
    assert (0, 1) in b.lagged_edges
    assert np.isfinite(b.auto_max)
