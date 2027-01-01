from unittest.mock import patch

import numpy as np
import pytest
from scipy.optimize import approx_fprime
from scipy.optimize import minimize as actual_minimize

from scripts.genesis18_hidden_guard import twins
from scripts.genesis18_innovation import innovations
from scripts.genesis20_spectral_graph import _fit, infer


def test_likelihood_gradient_independent_finite_differences():
    rng = np.random.default_rng(1507)
    y = rng.normal(size=(321, 2))
    d = rng.normal(size=(321, 2))
    seen = []

    def validate(fun, x0, **kwargs):
        point = np.array(x0) + rng.uniform(-0.004, 0.004, len(x0))
        g = fun(point)[1]
        numeric = approx_fprime(point, lambda a: fun(a)[0], 1.0e-7)
        np.testing.assert_allclose(g, numeric, rtol=2.0e-4, atol=3.0e-5)
        seen.append(1)
        return actual_minimize(fun, x0, **kwargs)

    with patch("scripts.genesis20_spectral_graph.minimize", validate):
        for delayed in (-2, 0, 3):
            for direct in (False, True):
                for hidden in (False, True):
                    assert np.isfinite(_fit(y, d, delayed, direct, hidden))
    assert len(seen) == 18


def test_evidence_is_only_an_observational_ranking():
    obs, same, do_effect, null = twins(431)
    np.testing.assert_allclose(obs, same, atol=1.0e-12)
    assert infer(obs) == infer(same)
    assert do_effect != null


def test_missing_and_short_receive_unchanged_baseline():
    rng = np.random.default_rng(39)
    a = rng.normal(size=(159, 3))
    b = rng.normal(size=(801, 3))
    b[::90, 2] = np.nan
    for data in (a, b):
        assert infer(data) == innovations(data)


def test_permutation_scale_and_no_input_mutation():
    rng = np.random.default_rng(90001)
    x = rng.normal(size=(745, 4))
    x[3:, 2] += 0.95 * x[:-3, 0]
    x[5:, 3] -= 0.8 * x[:-5, 2]
    before = x.copy()
    baseline = infer(x)
    assert baseline == {(0, 2, 3), (2, 3, 5)}
    perm = [2, 0, 3, 1]
    transformed = x[:, perm] * np.array([2, 4, 0.3, 0.4]) + [4, -3, 1, 8]
    assert {(perm[u], perm[v], t) for u, v, t in infer(transformed)} == baseline
    np.testing.assert_array_equal(x, before)


def test_empty_or_invalid_shape_and_order():
    assert infer(np.ones((300, 4))) == set()
    with pytest.raises(ValueError):
        infer(np.zeros(100))
    with pytest.raises(ValueError):
        infer(np.zeros((120, 2)), 0)


def test_envelope_preserves_every_disputed_triple_without_certification():
    from scripts.genesis20_spectral_envelope import GraphViews

    a, b, c = (1, 2, 3), (2, 3, 1), (3, 1, 2)
    views = GraphViews(frozenset([a, b]), frozenset([a, c]))
    assert views.both_prefer == {a}
    assert views.disputed == {b, c}
    assert views.possible_in_these_views == {a, b, c}
    assert views.certified is False
