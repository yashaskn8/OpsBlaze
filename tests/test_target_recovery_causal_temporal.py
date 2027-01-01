"""Controls for profiling structural memory separately from innovation AR."""

import numpy as np

from scripts.genesis29_temporal_joint_sparse import joint_sparse_hypotheses as baseline
from scripts.target_recovery_causal_temporal import _profile, joint_sparse_hypotheses


def test_refit_recovers_off_grid_noise_pole_and_own_autocorrelation():
    rng = np.random.default_rng(780)
    n = 900
    x = rng.normal(size=(n, 3))
    noise = rng.normal(size=n)
    for t in range(3, n):
        noise[t] -= 0.48 * noise[t - 1]
        x[t, 1] = 0.45 * x[t - 1, 1] + 0.9 * x[t - 2, 0] + noise[t]

    def design(t):
        return np.column_stack((x[t, 1], x[t - 1], x[t - 2], x[t - 3]))

    a, b = (design(np.arange(i, n - 4 + i)) for i in (4, 3))
    a -= a.mean(0)
    b -= b.mean(0)
    gram = (a.T @ a, a.T @ b, b.T @ b)
    beta, rho, var = _profile(
        gram, a.mean(0), b.mean(0), len(a), 1, 2, 3, np.zeros(10), 0.0
    )
    assert abs(rho + 0.48) < 0.12
    assert abs(beta[2] - 0.45) < 0.12
    assert abs(beta[4] - 0.9) < 0.12
    assert beta[1] == beta[7] == 0
    assert abs(var - 1.0) < 0.15


def test_validation_and_calibration_guard_fallback_unchanged():
    rng = np.random.default_rng(43)
    x = rng.normal(size=(320, 2))
    z = rng.normal(size=len(x))
    for verified in (True, False):
        scope = {
            "replicate_scope_verified": verified,
            "state_scope_verified": True,
            "white_errors_verified": True,
            "gaussian_ar_scope_verified": True,
        }
        assert joint_sparse_hypotheses(x, z, z, **scope) == baseline(x, z, z, **scope)


def test_measured_grid_keeps_missing_ticks_and_uses_joint_refit():
    rng = np.random.default_rng(391)
    n = 460
    signal = rng.normal(size=n)
    x = rng.normal(size=(n, 2))
    for t in range(2, n):
        signal[t] += 0.41 * signal[t - 1]
        x[t, 0] += signal[t - 1]
        x[t, 1] += 0.97 * x[t - 2, 0] - 0.51 * signal[t - 1]
    a = signal + rng.normal(size=n) * 0.55
    b = signal + rng.normal(size=n) * 0.58
    keep = np.arange(n) != 91
    x[153:159, 0] = np.nan
    actual = x[keep]
    before = actual.copy()
    kw = {
        "replicate_scope_verified": True,
        "state_scope_verified": True,
        "white_errors_verified": True,
        "gaussian_ar_scope_verified": True,
        "noninformative_missingness": True,
        "order": 3,
        "timestamps": np.flatnonzero(keep),
        "view_a_timestamps": np.arange(n),
        "view_b_timestamps": np.arange(n),
    }
    result = joint_sparse_hypotheses(actual, a, b, **kw)
    assert result.status == "conditional_joint_sparse_hypotheses_only"
    assert result.latent_missing_counts == (7, 1)
    assert result.edge_lags == {(0, 1, 2)}
    np.testing.assert_array_equal(actual, before)
    kw["noninformative_missingness"] = False
    assert joint_sparse_hypotheses(actual, a, b, **kw) == baseline(actual, a, b, **kw)
