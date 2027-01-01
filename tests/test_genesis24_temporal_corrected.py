import numpy as np
from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis24_temporal_corrected import (
    _indices,
    _noise,
    _noise_gram,
    _weighted,
    corrected_hypotheses,
)


def test_centered_ar_measurement_covariance_matches_explicit_clock_operator():
    rng = np.random.default_rng(6581)
    ticks = np.flatnonzero(rng.random(180) > 0.05)
    indices = _indices(ticks, 5)
    rows = np.flatnonzero(
        np.all(np.column_stack([z >= 0 for z in indices[1:]]), axis=1)
    )
    var = rng.uniform(0.05, 0.8, size=(len(ticks), 2))
    rho = 0.37
    order = 4
    m = len(rows)
    center = np.eye(m) - np.ones((m, m)) / m
    expected = np.zeros((8, 8))
    raw = np.zeros_like(expected)
    for j in range(2):
        operators = []
        for k in range(1, order + 1):
            op = np.zeros((m, len(ticks)))
            op[np.arange(m), indices[k][rows]] = 1.0
            op[np.arange(m), indices[k + 1][rows]] -= rho
            operators.append(op)
        for a, left in enumerate(operators):
            for b, right in enumerate(operators):
                i = j * order + a
                z = j * order + b
                expected[i, z] = np.sum((center @ left) * (center @ right) * var[:, j])
                raw[i, z] = np.sum(left * right * var[:, j])
    np.testing.assert_allclose(
        _noise_gram(indices, var, rows, rho, order, centered=True), expected, atol=1e-11
    )
    np.testing.assert_allclose(
        _noise_gram(indices, var, rows, rho, order, centered=False), raw, atol=1e-11
    )


def test_weighted_fusion_uses_independent_calibration_and_preserves_missing_samples():
    rng = np.random.default_rng(7921)
    z = rng.normal(size=(6000, 1))
    a = z + 0.25 * rng.normal(size=z.shape)
    b = z + 1.1 * rng.normal(size=z.shape)
    a[2::11] = np.nan
    b[2::13] = np.nan
    variance = _noise(a, b)
    assert variance is not None
    assert variance[0][0] < variance[0][1]
    fused, v = _weighted(a, b, variance)
    both = np.isfinite(a[:, 0]) & np.isfinite(b[:, 0])
    equal = (a[both] + b[both]) / 2
    assert np.mean((fused[both] - z[both]) ** 2) < np.mean((equal - z[both]) ** 2) * 0.4
    assert np.array_equal(
        np.isfinite(fused[:, 0]), np.isfinite(a[:, 0]) | np.isfinite(b[:, 0])
    )
    assert np.array_equal(np.isfinite(v[:, 0]), np.isfinite(fused[:, 0]))


def _case(n=900):
    rng = np.random.default_rng(5292)
    z = rng.normal(size=n)
    x = np.zeros((n, 4))
    noise = rng.normal(size=x.shape)
    for i in range(1, n):
        noise[i] += 0.27 * noise[i - 1]
        z[i] += 0.45 * z[i - 1]
    for t in range(4, n):
        x[t] = noise[t] + 0.31 * x[t - 1]
        x[t, 0] += 1.4 * z[t - 1]
        x[t, 1] += 0.90 * z[t - 3]
        x[t, 2] += 0.95 * x[t - 2, 1]
    return x, z + 0.35 * rng.normal(size=n), z + 0.85 * rng.normal(size=n)


def test_no_independent_white_error_declaration_cannot_modify_observational_graph():
    x, a, b = _case()
    base = matched_hypotheses(x).edge_lags
    r = corrected_hypotheses(
        x, a, b, replicate_scope_verified=True, state_scope_verified=True
    )
    assert r.status == "white_replicate_error_contract_missing"
    assert r.edge_lags == base and not r.changes and not r.noise_variances
    r = corrected_hypotheses(x, a, b, white_errors_verified=True)
    assert r.edge_lags == base and not r.changes


def test_identical_replicates_do_not_create_variance_correction():
    x, a, _ = _case()
    r = corrected_hypotheses(
        x,
        a,
        a,
        replicate_scope_verified=True,
        state_scope_verified=True,
        white_errors_verified=True,
    )
    assert r.status == "replicate_variance_unresolved"
    assert r.edge_lags == r.anchor
    assert not r.changes


def test_calibrated_two_filter_clock_gap_control_preserves_direct_lag_and_provenance():
    x, a, b = _case(n=1400)
    raw = x[:, [0, 1]].copy()
    exp = x.copy()
    poles = (0.44, 0.68)
    for j, p in enumerate(poles):
        for t in range(1, len(x)):
            exp[t, j] = p * exp[t - 1, j] + (1 - p) * x[t, j]
    raw[::7, 0] = np.nan
    raw[3::8, 1] = np.nan
    keep = np.flatnonzero(np.arange(len(x)) % 21 != 4)
    r = corrected_hypotheses(
        exp[keep],
        a[keep],
        b[keep],
        keep,
        keep,
        keep,
        raw=raw[keep],
        channel=(0, 1),
        raw_timestamps=keep,
        declared_poles=poles,
        evidence_verified=True,
        recurrence_verified=True,
        replicate_scope_verified=True,
        state_scope_verified=True,
        noninformative_missingness=True,
        white_errors_verified=True,
    )
    assert (1, 2, 2) in r.edge_lags
    assert sum(r.derived_counts) > 0
    assert r.status in (
        "conditional_eiv_hypotheses_only",
        "replicate_variance_unresolved",
    )
