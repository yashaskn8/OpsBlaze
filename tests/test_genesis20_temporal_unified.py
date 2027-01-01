import numpy as np
from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis20_temporal_unified import _cov, unified_hypotheses


def test_pairwise_moments_keep_same_mask_for_all_ar_polynomial_terms():
    rng = np.random.default_rng(172)
    a = rng.normal(size=(250, 3))
    b = rng.normal(size=(250, 3))
    ap = rng.normal(size=a.shape)
    bp = rng.normal(size=b.shape)
    a[::5, 0] = np.nan
    ap[::7, 1] = np.nan
    b[3::8, 2] = np.nan
    bp[2::9, 0] = np.nan
    moments, count = _cov(a, b, ap, bp, 48)
    rho = 0.47
    polynomial = moments[0] - rho * moments[1] + rho * rho * moments[2]
    direct = np.empty((3, 3))
    u = a - rho * ap
    v = b - rho * bp
    for i in range(3):
        for j in range(3):
            ok = np.isfinite(u[:, i]) & np.isfinite(v[:, j])
            xx = u[ok, i]
            yy = v[ok, j]
            direct[i, j] = np.mean((xx - xx.mean()) * (yy - yy.mean()))
    np.testing.assert_allclose(polynomial, (direct + direct.T) / 2, atol=1.0e-13)
    assert count < 250


def _controlled(seed=99811, n=1550):
    rng = np.random.default_rng(seed)
    z = rng.normal(size=n)
    x = np.zeros((n, 4))
    noise = rng.normal(size=x.shape)
    for t in range(1, n):
        noise[t] += [0.39, -0.24, 0.34, 0.21] * noise[t - 1]
        z[t] += 0.52 * z[t - 1]
    for t in range(4, n):
        x[t] = noise[t] + [0.32, 0.29, 0.43, 0.25] * x[t - 1]
        x[t, 0] += 1.15 * z[t - 1]
        x[t, 1] += 0.90 * z[t - 3]
        x[t, 2] += 0.91 * x[t - 2, 1]
    a = z + rng.normal(scale=0.42, size=n)
    b = z + rng.normal(scale=0.40, size=n)
    return x, a, b


def test_undeclared_scope_keeps_existing_observational_result():
    x, a, b = _controlled(n=500)
    base = matched_hypotheses(x).edge_lags
    r = unified_hypotheses(x, a, b, replicate_scope_verified=True)
    assert r.edge_lags == base and not r.adjusted_targets
    x[::7, 2] = np.nan
    r = unified_hypotheses(
        x, a, b, replicate_scope_verified=True, state_scope_verified=True
    )
    assert r.status == "missingness_contract_not_established"
    assert not r.adjusted_targets


def test_duplicate_and_identical_replicate_controls_do_not_adjust():
    x, a, b = _controlled(n=550)
    t = np.arange(len(x))
    bad = t.copy()
    bad[71] = bad[70]
    kw = dict(
        replicate_scope_verified=True,
        state_scope_verified=True,
        noninformative_missingness=True,
    )
    r = unified_hypotheses(x, a, b, t, bad, t, **kw)
    assert not r.adjusted_targets and r.status == "replicate_clock_or_shape_invalid"
    r = unified_hypotheses(x, a, a, t, t, t, **kw)
    assert not r.adjusted_targets and r.status == "replicated_moments_unresolved"


def test_source_supported_gap_aware_adjustment_preserves_true_direct_lag():
    x, a, b = _controlled()
    x[::23, 3] = np.nan
    a[::31] = np.nan
    b[::29] = np.nan
    keep = np.arange(len(x)) % 17 != 8
    t = np.flatnonzero(keep)
    r = unified_hypotheses(
        x[keep],
        a[keep],
        b[keep],
        t,
        t,
        t,
        replicate_scope_verified=True,
        state_scope_verified=True,
        noninformative_missingness=True,
    )
    assert (1, 2, 2) in r.edge_lags
    assert r.adjusted_targets
    assert r.status == "conditional_replicated_moment_hypotheses_only"


def test_combined_evidence_counts_and_clock_scope_are_preserved():
    x, a, b = _controlled(n=1200)
    export = x.copy()
    raw = x[:, [0, 1]].copy()
    poles = (0.41, 0.69)
    for j, phi in zip((0, 1), poles, strict=True):
        for t in range(1, len(x)):
            export[t, j] = phi * export[t - 1, j] + (1 - phi) * x[t, j]
    raw[::9, 0] = np.nan
    raw[3::7, 1] = np.nan
    keep = np.arange(len(x)) % 19 != 5
    t = np.flatnonzero(keep)
    kw = dict(
        raw=raw[keep],
        channel=(0, 1),
        raw_timestamps=t,
        declared_poles=poles,
        evidence_verified=True,
        recurrence_verified=True,
        replicate_scope_verified=True,
        state_scope_verified=True,
        noninformative_missingness=True,
    )
    r = unified_hypotheses(export[keep], a[keep], b[keep], t, t, t, **kw)
    assert sum(r.derived_counts) > 0
    assert r.adjusted_targets
    assert (1, 2, 2) in r.edge_lags
    kw["evidence_verified"] = False
    r = unified_hypotheses(export[keep], a[keep], b[keep], t, t, t, **kw)
    assert r.status == "unresolved_calibrated_state" and not r.adjusted_targets
