"""Exact algebra and scope controls for the frozen joint conditional posterior."""

import numpy as np
from scipy.linalg import cholesky_banded
from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis28_temporal_latent_em import (
    _posterior,
    _prior,
    _selected_inverse,
    latent_em_hypotheses,
)


def _dense_ab(ab):
    n = ab.shape[1]
    result = np.zeros((n, n))
    for k in range(len(ab)):
        i = np.arange(n - k)
        result[i + k, i] = ab[k, : n - k]
        result[i, i + k] = ab[k, : n - k]
    return result


def test_banded_selected_covariance_matches_independent_dense_inverse():
    rng = np.random.default_rng(2951)
    n = 72
    w = 5
    L = np.eye(n) * 2
    for i in range(n):
        for j in range(max(0, i - w), i):
            L[i, j] = rng.normal() * 0.2
    P = L @ L.T
    ab = np.zeros((w + 1, n))
    for k in range(w + 1):
        ab[k, : n - k] = np.diag(P, -k)
    selected = _selected_inverse(cholesky_banded(ab, lower=True))
    inverse = np.linalg.inv(P)
    for k in range(w + 1):
        np.testing.assert_allclose(
            selected[k, : n - k], np.diag(inverse, -k), atol=1e-12
        )


def test_stationary_driver_prior_uses_actual_clock_gap_not_row_adjacency():
    ticks = np.array([0, 1, 2, 6, 7, 19, 20, 21, 25])
    n = len(ticks)
    phi = 0.62
    variance = 1.3
    Q, r = _prior(
        np.full(n, np.nan), np.full(n, np.nan), ticks, 4, variance, phi, 0.2, 0.5
    )
    dense = np.linalg.inv(_dense_ab(Q))
    expected = variance * phi ** np.abs(ticks[:, None] - ticks[None, :])
    np.testing.assert_allclose(dense, expected, atol=1e-12)
    assert not np.any(r)


def test_joint_posterior_and_marginal_objective_equal_dense_model():
    rng = np.random.default_rng(721)
    n = 45
    order = 3
    ticks = np.arange(n)
    a = rng.normal(size=n)
    b = rng.normal(size=n)
    a[::5] = np.nan
    b[::6] = np.nan
    Q, r = _prior(a, b, ticks, order + 1, 1.4, 0.37, 0.29, 0.51)
    rows = np.arange(order + 2, n)
    idx = np.column_stack([rows - k for k in range(1, order + 2)])
    y = rng.normal(size=len(rows))
    yp = rng.normal(size=len(rows))
    A = rng.normal(size=(len(rows), 2))
    B = rng.normal(size=A.shape)
    beta = np.array([0.1, 0.35, -0.18])
    c = np.array([0.5, -0.3, 0.7])
    rho = 0.32
    sigma = 0.73
    mean, cov, obj = _posterior(
        Q, r, [(y, yp, A, B, idx)], [(beta, c, rho, sigma)], covariance=True
    )
    precision = _dense_ab(Q)
    res = y - rho * yp - np.column_stack([np.ones(len(y)), A - rho * B]) @ beta
    obs = np.zeros((len(rows), n))
    w = np.r_[c, 0.0] - rho * np.r_[0.0, c]
    for j in range(order + 1):
        obs[np.arange(len(rows)), idx[:, j]] += w[j]
    expected_Q = precision + obs.T @ obs / sigma
    rhs = r + obs.T @ res / sigma
    expected_mean = np.linalg.solve(expected_Q, rhs)
    inv = np.linalg.inv(expected_Q)
    expected_obj = (
        len(y) * np.log(sigma)
        + res @ res / sigma
        + np.linalg.slogdet(expected_Q)[1]
        - rhs @ expected_mean
    )
    np.testing.assert_allclose(mean, expected_mean, atol=1e-11)
    for k in range(order + 2):
        np.testing.assert_allclose(cov[k, : n - k], np.diag(inv, -k), atol=1e-11)
    np.testing.assert_allclose(obj, expected_obj, atol=1e-10)


def test_invalid_gaussian_or_replicate_scope_preserves_observation_only_hypotheses():
    rng = np.random.default_rng(31)
    x = rng.normal(size=(300, 3))
    a = rng.normal(size=(300,))
    b = a + rng.normal(size=300)
    base = matched_hypotheses(x).edge_lags
    r = latent_em_hypotheses(
        x,
        a,
        b,
        replicate_scope_verified=True,
        state_scope_verified=True,
        white_errors_verified=True,
    )
    assert r.status == "joint_gaussian_scope_not_established"
    assert r.edge_lags == base
    assert not r.latent_parameters


def test_single_driver_declared_scope_produces_only_conditional_hypotheses():
    rng = np.random.default_rng(8)
    n = 620
    driver = rng.normal(size=n)
    x = rng.normal(size=(n, 3))
    for t in range(1, n):
        driver[t] += 0.5 * driver[t - 1]
    x[1:, 0] += driver[:-1]
    x[3:, 1] += driver[:-3]
    x[2:, 2] += 0.85 * x[:-2, 1]
    a = driver + 0.4 * rng.normal(size=n)
    b = driver + 0.6 * rng.normal(size=n)
    r = latent_em_hypotheses(
        x,
        a,
        b,
        replicate_scope_verified=True,
        state_scope_verified=True,
        white_errors_verified=True,
        gaussian_ar_scope_verified=True,
    )
    assert (1, 2, 2) in r.edge_lags
    assert r.status in (
        "conditional_joint_gaussian_hypotheses_only",
        "latent_calibration_or_support_unresolved",
    )
    assert r.competing_edge_lags
