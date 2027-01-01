import numpy as np
import pytest

from scripts.genesis18_hidden_guard import twins
from scripts.genesis19_temporal import temporal_hypotheses
from scripts.genesis20_temporal import _lag_views, matched_hypotheses


def _chain(seed=17593, n=690):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, 6))
    x[2:, 2] += 1.3 * x[:-2, 0]
    x[3:, 2] -= 0.75 * x[:-3, 1]
    x[2:, 3] += 1.2 * x[:-2, 2]
    return x, {(0, 2, 2), (1, 2, 3), (2, 3, 2)}


def test_missing_unrelated_channel_does_not_veto_observed_graph():
    x, truth = _chain()
    x[np.arange(len(x)) % 2 == 0, 5] = np.nan
    before = x.copy()
    assert temporal_hypotheses(x).status == "insufficient_joint_windows"
    r = matched_hypotheses(x)
    np.testing.assert_array_equal(x, before)
    assert r.inherited_joint_windows == 0
    assert r.edge_lags == truth
    assert r.status == "observational_hypothesis_only"


def test_clock_uses_exact_endpoints_not_adjacent_row_order():
    x = np.asarray([[5.0], [7.0], [8.0]])
    v = _lag_views(x, [0.0, 2.0, 3.0], 1.0, 3)
    np.testing.assert_equal(v[1][:, 0], [np.nan, np.nan, 7.0])
    np.testing.assert_equal(v[2][:, 0], [np.nan, 5.0, np.nan])
    np.testing.assert_equal(v[3][:, 0], [np.nan, np.nan, 5.0])
    x, truth = _chain()
    rows = np.arange(len(x)) % 9 != 3
    r = matched_hypotheses(x[rows], timestamps=np.flatnonzero(rows))
    assert r.edge_lags == truth


def test_time_validation_does_not_synthesize_observations():
    x, _ = _chain()
    assert not matched_hypotheses(x, timestamps=50.0 * np.arange(len(x))).edge_lags
    assert not matched_hypotheses(np.full_like(x, np.nan)).edge_lags
    with pytest.raises(ValueError):
        matched_hypotheses(x, timestamps=np.arange(len(x))[::-1])


def test_local_hypotheses_are_not_causal_certificates():
    left, right, a, b = twins(919)
    assert a != b
    l_result, r = matched_hypotheses(left), matched_hypotheses(right)
    assert l_result.edge_lags == r.edge_lags
    assert l_result.status == r.status == "observational_hypothesis_only"


def test_filters_are_compared_against_physical_and_no_memory_sources():
    raw, g = _chain()
    inferred = matched_hypotheses(raw)
    assert inferred.edge_lags == g
    x = raw.copy()
    for t in range(1, len(x)):
        x[t, 2] += 0.58 * x[t - 1, 2]
    new = matched_hypotheses(x)
    assert new.edge_lags == g
    assert new.status == "observational_hypothesis_only"
