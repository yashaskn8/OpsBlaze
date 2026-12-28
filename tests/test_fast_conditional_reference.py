"""Deterministic recurrence and state-continuity controls, not field accuracy."""
import numpy as np
import pytest

from backend.evaluation.fast_conditional_reference import (
    FastConditionalReference,
    _adapt_chunk,
    _prior_filter,
    immediate_hysteresis,
)


def test_prior_filter_matches_scalar_recurrence_and_chunks():
    rng = np.random.default_rng(731)
    x, initial = rng.normal(size=(4200, 4)), rng.normal(size=4)
    expected = []
    state = initial.copy()
    for row in x:
        expected.append(state.copy())
        state += .01 * (row - state)
    a, end = _prior_filter(x, initial, .01)
    b, middle = _prior_filter(x[:2048], initial, .01)
    c, last = _prior_filter(x[2048:], middle, .01)
    np.testing.assert_allclose(a, expected, atol=1e-12, rtol=1e-12)
    np.testing.assert_allclose(np.vstack([b,c]), a, atol=1e-12, rtol=1e-12)
    np.testing.assert_allclose(end, last, atol=1e-12, rtol=1e-12)


def test_extreme_current_row_not_in_prior_reference():
    x = np.zeros((8, 2))
    other = x.copy()
    other[3, 0] = 1e9
    base, _, _ = _adapt_chunk(x, np.zeros(2), np.ones(2))
    changed, _, _ = _adapt_chunk(other, np.zeros(2), np.ones(2))
    np.testing.assert_array_equal(base[:3], changed[:3])
    assert changed[3, 0] > 20
    assert changed[4, 0] < .03
    np.testing.assert_array_equal(base[:, 1], changed[:, 1])


def test_hysteresis_has_immediate_entry_release_and_no_cooldown():
    s = np.array([0., 1., 1.5, 1., .5, 1.3, 0., 2., 1., .5])
    expect = [False, False, True, True, False, True, False, True, True, False]
    np.testing.assert_array_equal(immediate_hysteresis(s,1.,.5), expect)
    np.testing.assert_array_equal(immediate_hysteresis(s,1.,1.), s > 1.)
    np.testing.assert_array_equal(immediate_hysteresis(s[:7],1.,.5), expect[:7])


def test_prefix_causality_across_chunk_boundary_and_constant_ties():
    rng = np.random.default_rng(317)
    x = rng.normal(size=(6400, 3))
    x[:,1] += x[:,0]
    m = FastConditionalReference.fit(x[:1600])
    for adaptive in (False, True):
        a = m.score(x[1600:], adaptive=adaptive)
        b = m.score(x[1600:4101], adaptive=adaptive)
        np.testing.assert_allclose(a[:len(b)], b, atol=1e-12, rtol=1e-12)
    model = FastConditionalReference.fit(np.ones((200, 3)))
    np.testing.assert_array_equal(model.score(np.ones((15,3)),adaptive=True), np.zeros(15))
    with pytest.raises(ValueError):
        model.score(np.ones((15,4)),adaptive=True)
