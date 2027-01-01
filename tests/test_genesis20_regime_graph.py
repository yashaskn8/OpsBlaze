import numpy as np
from scipy.optimize import approx_fprime

from scripts.genesis20_regime_graph import _summaries, _term, rank
from scripts.genesis20_spectral_graph import infer as spectral


def test_joint_whittle_term_gradient_for_direct_and_shared_variants():
    rng = np.random.default_rng(741)
    for phase in (-3, 0, 2):
        x = rng.normal(size=(221, 2))
        z = rng.normal(size=(221, 2))
        s = _summaries(x, z, phase)
        for hidden in (False, True):
            init = np.array(
                [0.25, -0.31, 0.4, 0.7]
                + ([0.36, 0.3, -0.4] if hidden else [])
                + [0.41, -0.23]
            )

            def f(p, hidden=hidden, s=s):
                start = p[:4]
                h, f0, g = p[4:7] if hidden else (0.0, 0.0, 0.0)
                return _term(s, *start, h, f0, g, p[-2:], hidden)

            got = f(init)
            approx = approx_fprime(init, lambda p: f(p)[0], 1e-7)
            np.testing.assert_allclose(
                np.r_[got[1], got[2]], approx, rtol=2e-5, atol=4e-4
            )


def test_short_or_incomplete_record_keeps_spectral_alternatives():
    x = np.random.default_rng(11).normal(size=(200, 3))
    x[3:, 2] += 0.9 * x[:-3, 0]
    for data in (x, np.where(np.arange(len(x))[:, None] == 70, np.nan, x)):
        out = rank(data)
        assert out.common_graph == spectral(data)
        assert out.certified is False


def test_true_stable_lag_and_both_chronological_views():
    rng = np.random.default_rng(909)
    x = rng.normal(size=(800, 3))
    x[400:, 0] *= 2.1
    x[3:, 2] += 0.9 * x[:-3, 0]
    prior = x.copy()
    out = rank(x)
    assert out.common_graph == {(0, 2, 3)}
    assert out.pooled_spectral == {(0, 2, 3)}
    assert out.segment_graphs[0] == out.segment_graphs[1] == {(0, 2, 3)}
    assert out.common_graph <= out.screened_alternatives
    assert not out.certified
    np.testing.assert_array_equal(x, prior)
