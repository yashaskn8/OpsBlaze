"""Dense independent numerical oracle for the replicated-state experiment."""

import numpy as np
from scripts.genesis30_temporal_adaptive_states import (
    _adapt,
    _posterior,
    _calibrate,
    _fuse,
    _moments,
    joint_adaptive_hypotheses,
)


def _fixture():
    rng = np.random.default_rng(440)
    n, d, q, p = 14, 2, 2, 2
    D = d + q
    values = rng.normal(size=(n, D))
    values[3, 0] = np.nan
    values[2, 1] = np.nan
    values[8:10, :d] = np.nan
    values[:, d:] = np.nan
    ids = np.full(values.shape, -1, dtype=int)
    ids[~np.isfinite(values)] = np.arange(np.isnan(values).sum())
    v1 = rng.normal(size=(n, q))
    v2 = rng.normal(size=(n, q))
    v1[3, 0] = np.nan
    v2[8, 1] = np.nan
    v1[2, :] = np.nan
    S = np.array([[1.2, 0.4], [0.4, 0.9]])
    F = np.array([[0.35, 0.15], [-0.1, 0.45]])
    Q = np.array([[0.9, 0.25], [0.25, 0.65]])
    R1 = np.array([[0.5, 0.09], [0.09, 0.7]])
    R2 = np.array([[0.8, -0.1], [-0.1, 0.3]])
    params = []
    for j in range(d):
        beta = np.r_[0.03, rng.normal(scale=0.12, size=p * D)]
        params.append((beta, 0.25 - 0.15 * j, 0.65 + 0.1 * j))
    return values, ids, v1, v2, S, F, Q, R1, R2, params, p, d


def _dense_oracle(observed, ids, a, b, S, F, Q, Ra, Rb, params, p, d):
    """Construct design equations independently of sparse precision assembly."""
    n, D = observed.shape
    q = D - d
    nu = np.count_nonzero(ids >= 0)
    G = np.zeros((nu, nu))
    h = np.zeros(nu)
    const = 0.0

    def add(terms, offset, covariance):
        nonlocal const
        A = np.zeros((len(terms), nu))
        c = np.asarray(offset, dtype=float).copy()
        for j, entries in enumerate(terms):
            for t, u, w in entries:
                ix = ids[t, u]
                if ix < 0:
                    c[j] += w * observed[t, u]
                else:
                    A[j, ix] += w
        prec = np.linalg.inv(covariance)
        G[:] += A.T @ prec @ A
        h[:] -= A.T @ prec @ c
        const += c @ prec @ c + np.linalg.slogdet(covariance)[1]

    add([[(0, d + j, 1.0)] for j in range(q)], np.zeros(q), S)
    for t in range(1, n):
        add(
            [
                [(t, d + j, 1.0), *[(t - 1, d + k, -F[j, k]) for k in range(q)]]
                for j in range(q)
            ],
            np.zeros(q),
            Q,
        )
    for view, R in [(a, Ra), (b, Rb)]:
        for t in range(n):
            cols = np.flatnonzero(np.isfinite(view[t]))
            if len(cols):
                add(
                    [[(t, d + j, 1.0)] for j in cols],
                    -view[t, cols],
                    R[np.ix_(cols, cols)],
                )
    for t in range(p + 1):
        for j in range(d):
            if ids[t, j] >= 0:
                add([[(t, j, 1.0)]], [0.0], np.array([[4.0]]))
    for t in range(p + 1, n):
        for j, (beta, rho, sigma) in enumerate(params):
            terms = [(t, j, 1.0), (t - 1, j, -rho)]
            for k in range(1, p + 1):
                for u in range(D):
                    w = beta[1 + (k - 1) * D + u]
                    terms.extend([(t - k, u, -w), (t - k - 1, u, rho * w)])
            add([terms], [-beta[0]], np.array([[sigma]]))
    m = np.linalg.solve(G, h)
    C = np.linalg.inv(G)
    obj = const + np.linalg.slogdet(G)[1] - h @ m
    return m, C, obj


def test_joint_posterior_and_selected_covariance():
    args = _fixture()
    actual, cov, obj = _posterior(*args)
    mean, exact, likelihood = _dense_oracle(*args)
    x, ids = args[:2]
    assert np.array_equal(actual[ids < 0], x[ids < 0])
    assert np.allclose(actual[ids >= 0], mean, rtol=1e-11, atol=1e-11)
    assert abs(obj - likelihood) < 1e-10
    for i in range(len(mean)):
        j = np.arange(i, min(len(mean), i + cov.shape[0]))
        assert np.allclose(cov[j - i, i], exact[i, j], rtol=1e-11, atol=1e-11)


def test_nuisance_adaptation_nonincreasing_marginal_objective():
    args = _fixture()
    actual, cov, obj = _posterior(*args)
    x, ids, a, b, S, F, Q, Ra, Rb, params, p, d = args
    update = _adapt(actual, ids, cov, a, b, d, F, Q, Ra, Rb)
    assert update is not None
    f, q, ra, rb = update
    _, _, new = _posterior(x, ids, a, b, S, f, q, ra, rb, params, p, d)
    assert new <= obj + 1e-9


def test_complete_moment_oracle():
    args = _fixture()
    actual, cov, _ = _posterior(*args)
    x, ids, _, _, _, _, _, _, _, _, p, d = args
    mean, exact, _ = _dense_oracle(*args)
    G00, G01, G11, mu0, mu1, n = _moments(actual, ids, cov, p, d)
    D = actual.shape[1]
    terms = [(0, j) for j in range(d)] + [
        (k, u) for k in range(1, p + 1) for u in range(D)
    ]
    mats = [
        np.array(
            [[actual[t - k - shift, u] for k, u in terms] for t in range(p + 1, len(x))]
        )
        for shift in (0, 1)
    ]
    indices = [
        np.array(
            [[ids[t - k - shift, u] for k, u in terms] for t in range(p + 1, len(x))]
        )
        for shift in (0, 1)
    ]

    def oracle(i, j):
        v = mats[i].T @ mats[j]
        for a, b in zip(indices[i], indices[j], strict=True):
            for u, ui in enumerate(a):
                for w, wi in enumerate(b):
                    if ui >= 0 and wi >= 0:
                        v[u, w] += exact[ui, wi]
        return v

    assert n == len(mats[0])
    assert np.allclose(G00, oracle(0, 0), atol=1e-10)
    assert np.allclose(G01, oracle(0, 1), atol=1e-10)
    assert np.allclose(G11, oracle(1, 1), atol=1e-10)
    assert np.allclose(mu0, mats[0].sum(0))
    assert np.allclose(mu1, mats[1].sum(0))


def _plant(seed, n=360):
    rng = np.random.default_rng(seed)
    q = 2
    z = np.zeros((n, q))
    F = np.array([[0.4, 0.1], [-0.12, 0.5]])
    Q = np.array([[1.0, 0.22], [0.22, 0.8]])
    R1 = np.array([[0.4, 0.08], [0.08, 0.55]])
    R2 = np.array([[0.65, -0.1], [-0.1, 0.35]])
    a = rng.multivariate_normal(np.zeros(q), R1, size=n)
    b = rng.multivariate_normal(np.zeros(q), R2, size=n)
    x = rng.normal(scale=0.15, size=(n, 3))
    for t in range(2, n):
        z[t] = F @ z[t - 1] + rng.multivariate_normal(np.zeros(q), Q)
        x[t, 0] += 0.25 * x[t - 1, 0] + 0.2 * z[t - 1, 0]
        x[t, 1] += 0.7 * x[t - 1, 0] + 0.1 * z[t - 2, 1]
        x[t, 2] += 0.65 * x[t - 2, 1] + 0.15 * z[t - 1, 0]
    a += z
    b += z
    x[rng.choice(n, 30, replace=False), 2] = np.nan
    a[rng.choice(n, 30, replace=False), 0] = np.nan
    b[rng.choice(n, 25, replace=False), 1] = np.nan
    return x, a, b


def test_vector_scope_and_fused_measurement():
    x, a, b = _plant(19)
    calibration = _calibrate(a, b, np.arange(len(x)))
    assert calibration is not None
    ac, bc, S, F, Q, Ra, Rb = calibration
    mean = _fuse(ac, bc, Ra, Rb)
    for t in (0, 8, 150):
        if np.isfinite(ac[t]).all() and np.isfinite(bc[t]).all():
            expected = np.linalg.solve(
                np.linalg.inv(Ra) + np.linalg.inv(Rb),
                np.linalg.solve(Ra, ac[t]) + np.linalg.solve(Rb, bc[t]),
            )
            assert np.allclose(mean[t], expected)
    invalid = joint_adaptive_hypotheses(x, a, b, order=2)
    no_scope = joint_adaptive_hypotheses(x, order=2)
    assert invalid.edge_lags == no_scope.edge_lags
    assert invalid.status == "joint_gaussian_scope_not_established"
    assert not invalid.stable_hypothesis
