"""Exact algebra and scope tests for the frozen full-state joint EM."""

import numpy as np
from scipy.linalg import cholesky_banded
from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis29_temporal_joint_sparse import (
    _posterior,
    _selected,
    joint_sparse_hypotheses,
)


def test_vectorized_selected_inverse_matches_full_inverse():
    rng = np.random.default_rng(571)
    n = 48
    w = 5
    L = np.eye(n) * 2
    for i in range(n):
        for j in range(max(0, i - w), i):
            L[i, j] = 0.2 * rng.normal()
    Q = L @ L.T
    ab = np.zeros((w + 1, n))
    for k in range(w + 1):
        ab[k, : n - k] = np.diag(Q, -k)
    S = _selected(cholesky_banded(ab, lower=True))
    inverse = np.linalg.inv(Q)
    for k in range(w + 1):
        np.testing.assert_allclose(S[k, : n - k], np.diag(inverse, -k), atol=1e-12)


def test_joint_missing_physical_and_latent_posterior_matches_dense_conditioning():
    rng = np.random.default_rng(64)
    n, d, p = 22, 2, 2
    D = d + 1
    actual = rng.normal(size=(n, D))
    actual[:, d] = np.nan
    actual[4:7, 0] = np.nan
    actual[11:15, 1] = np.nan
    ids = np.full_like(actual, -1, dtype=int)
    ids[~np.isfinite(actual)] = np.arange(np.sum(~np.isfinite(actual)))
    a = rng.normal(size=n)
    b = rng.normal(size=n)
    a[::4] = np.nan
    b[::5] = np.nan
    var, phi, va, vb = 1.3, 0.42, 0.31, 0.55
    params = [
        (np.array([0.1, 0.2, 0.1, 0.45, -0.2, 0.1, 0.05]), 0.35, 0.8),
        (np.array([-0.2, 0.15, 0.3, 0.2, 0.35, -0.1, 0.6]), -0.2, 1.1),
    ]
    mean, S, obj = _posterior(actual, ids, a, b, var, phi, va, vb, params, p)
    size = n * D
    P = np.zeros((size, size))
    r = np.zeros(size)

    def add(coeff, response, variance):
        nonlocal P, r
        P += np.outer(coeff, coeff) / variance
        r += coeff * response / variance

    f = np.zeros(size)
    f[d] = 1.0
    add(f, 0.0, var)
    for t in range(1, n):
        f = np.zeros(size)
        f[t * D + d] = 1.0
        f[(t - 1) * D + d] = -phi
        add(f, 0.0, var * (1 - phi**2))
    for t in range(n):
        for values, noise in ((a, va), (b, vb)):
            if np.isfinite(values[t]):
                f = np.zeros(size)
                f[t * D + d] = 1.0
                add(f, values[t], noise)
    for t in range(p + 1):
        for j in range(d):
            f = np.zeros(size)
            f[t * D + j] = 1.0
            add(f, 0.0, 4.0)
    for j, (coef, rho, sigma) in enumerate(params):

        def equation(t, target=j, coefficients=coef):
            f = np.zeros(size)
            f[t * D + target] = 1.0
            for k in range(1, p + 1):
                for u in range(D):
                    f[(t - k) * D + u] -= coefficients[1 + (k - 1) * D + u]
            return f

        for t in range(p + 1, n):
            add(equation(t) - rho * equation(t - 1), coef[0], sigma)
    unknown = np.flatnonzero(ids.ravel() >= 0)
    known = np.flatnonzero(ids.ravel() < 0)
    Q = P[np.ix_(unknown, unknown)]
    rhs = r[unknown] - P[np.ix_(unknown, known)] @ actual.ravel()[known]
    expected = np.linalg.solve(Q, rhs)
    np.testing.assert_allclose(mean.ravel()[unknown], expected, atol=1e-11)
    np.testing.assert_array_equal(mean.ravel()[known], actual.ravel()[known])
    inv = np.linalg.inv(Q)
    for k in range(len(S)):
        np.testing.assert_allclose(S[k, : len(inv) - k], np.diag(inv, -k), atol=1e-11)
    assert np.isfinite(obj)


def _case():
    rng = np.random.default_rng(312)
    n = 400
    z = rng.normal(size=n)
    x = rng.normal(size=(n, 3)) * 0.6
    for t in range(2, n):
        z[t] += 0.4 * z[t - 1]
        x[t, 0] += 0.7 * z[t - 1]
        x[t, 1] += 0.9 * z[t - 2]
        x[t, 2] += 0.8 * x[t - 2, 1]
    a = z + rng.normal(size=n) * 0.3
    b = z + rng.normal(size=n) * 0.5
    x[::19, 2] = np.nan
    return x, a, b


def test_joint_missing_state_example_uses_posterior_not_inserted_observations():
    x, a, b = _case()
    before = x.copy()
    r = joint_sparse_hypotheses(
        x,
        a,
        b,
        replicate_scope_verified=True,
        state_scope_verified=True,
        white_errors_verified=True,
        gaussian_ar_scope_verified=True,
        noninformative_missingness=True,
    )
    assert r.status == "conditional_joint_sparse_hypotheses_only"
    assert (1, 2, 2) in r.edge_lags
    assert r.latent_missing_counts == (0, 0, 22)
    np.testing.assert_array_equal(x, before)
    assert len(r.scores) >= 2


def test_missing_scope_preserves_observation_fallback():
    x, a, b = _case()
    base = matched_hypotheses(x).edge_lags
    r = joint_sparse_hypotheses(
        x,
        a,
        b,
        replicate_scope_verified=True,
        state_scope_verified=True,
        white_errors_verified=True,
    )
    assert r.status == "joint_gaussian_scope_not_established"
    assert r.edge_lags == base and not r.scores


def test_unbounded_grid_declines_instead_of_inventing_clock_states():
    x, a, b = _case()
    ticks = np.arange(len(x))
    ticks[200:] += 100000
    r = joint_sparse_hypotheses(
        x,
        a,
        b,
        ticks,
        ticks,
        ticks,
        replicate_scope_verified=True,
        state_scope_verified=True,
        white_errors_verified=True,
        gaussian_ar_scope_verified=True,
        noninformative_missingness=True,
    )
    assert r.status == "joint_grid_scope_limit"
    assert not r.scores and not r.latent_missing_counts
