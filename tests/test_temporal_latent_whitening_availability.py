"""Residual availability distinguishes a completed VAR fit from lag screening."""

import numpy as np
from backend.investigator.temporal_latent import (
    _robust_standardize_masked,
    discover_multilag_edges,
)


def _expected_fit(data, order, max_lag=6):
    zw, _ = _robust_standardize_masked(data)
    n, d = zw.shape
    start = min(max_lag, max(1, (n - 24) // max(d + 2, 4)))
    valid = np.isfinite(zw[start:]).all(axis=1)
    for k in range(1, start + 1):
        valid &= np.isfinite(zw[start - k : n - k]).all(axis=1)
    y = zw[start:][valid]
    X = np.column_stack(
        [np.ones(len(y)), *[zw[start - k : n - k][valid] for k in range(1, order + 1)]]
    )
    regularizer = np.eye(X.shape[1]) * 1.5
    regularizer[0, 0] = 0.0
    beta = np.linalg.solve(X.T @ X + regularizer, X.T @ y)
    return y - X @ beta


def test_unrelated_missing_observations_do_not_fabricate_a_whitened_fit():
    rng = np.random.default_rng(558)
    x = rng.normal(size=(450, 4))
    x[2:, 1] += 0.95 * x[:-2, 0]
    x[::2, 3] = np.nan
    result = discover_multilag_edges(x)
    assert result.missing_rows_masked == 225
    assert result.selected_lag_order == 3
    assert result.lag_bic_curve == ((0, 0.0),)
    assert (0, 1) in result.lagged_edges
    assert 2 in result.edge_lags[(0, 1)]
    assert result.whitened_residuals.shape == (0, 4)


def test_entirely_missing_sensor_remains_missing():
    rng = np.random.default_rng(742)
    x = rng.normal(size=(420, 4))
    x[3:, 1] += 0.9 * x[:-3, 0]
    x[:, 3] = np.nan
    standard, masked = _robust_standardize_masked(x)
    assert masked == len(x)
    assert np.isnan(standard[:, 3]).all()
    result = discover_multilag_edges(x)
    assert (0, 1) in result.lagged_edges
    assert result.whitened_residuals.shape == (0, 4)


def test_complete_selected_positive_var_has_real_whitened_rows():
    rng = np.random.default_rng(732)
    x = rng.normal(size=(720, 4))
    x[3:, 1] += 1.15 * x[:-3, 0]
    result = discover_multilag_edges(x)
    order = result.selected_lag_order
    assert order >= 1 and len(result.lag_bic_curve) > 1
    expected = _expected_fit(x, order)
    assert len(expected) > 32
    np.testing.assert_array_equal(result.whitened_residuals, expected)


def test_supported_partial_data_fit_contains_only_complete_observed_windows():
    rng = np.random.default_rng(1368)
    x = rng.normal(size=(800, 4))
    x[2:, 1] += 1.25 * x[:-2, 0]
    x[rng.random(x.shape) < 0.01] = np.nan
    result = discover_multilag_edges(x)
    assert result.missing_rows_masked > 0
    assert result.selected_lag_order >= 1 and len(result.lag_bic_curve) > 1
    expected = _expected_fit(x, result.selected_lag_order)
    assert 32 < len(expected) < len(x)
    np.testing.assert_array_equal(result.whitened_residuals, expected)


def test_unfitted_short_or_null_window_never_claims_whitening():
    short = np.ones((18, 3))
    assert discover_multilag_edges(short).whitened_residuals.shape == (0, 3)
    null = np.random.default_rng(5589).normal(size=(360, 4))
    result = discover_multilag_edges(null, check_nonlinear=False)
    assert result.selected_lag_order == 0
    assert result.whitened_residuals.shape == (0, 4)
