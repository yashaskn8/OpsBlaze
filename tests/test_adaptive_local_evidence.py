"""Causal, bounded-reference and evidence-accumulator invariants."""

import numpy as np
import pytest

from backend.evaluation.adaptive_local_evidence import (
    AdaptiveLocalEvidence,
    _accumulate,
    _adaptive_evidence,
)


def test_adaptive_reference_scores_before_updating_and_has_bounded_influence():
    quiet = np.zeros((6, 2))
    perturb = quiet.copy()
    perturb[1, 0] = 1e6
    original = _adaptive_evidence(quiet)
    changed = _adaptive_evidence(perturb)
    assert np.array_equal(original[:1], changed[:1])
    # Large impulses have finite scores but cannot move the reference by
    # an amount comparable to the impulse, and do not affect the other channel.
    assert changed[1, 0] > 10
    assert changed[2, 0] < .01
    np.testing.assert_array_equal(original[:, 1], changed[:, 1])


def test_sequential_evidence_recovers_and_never_uses_future():
    surprise = np.array([0., 0., 4., 4., 4., 0., 0., 0., 0., 0., 0., 0.])
    state = _accumulate(surprise)
    np.testing.assert_array_equal(state[:5], _accumulate(surprise[:5]))
    assert state[2] < state[3] < state[4]
    assert state[-1] == 0
    assert _accumulate(np.array([1e8]))[0] == 4


def test_prefix_invariance_constant_input_and_invalid_channels():
    rng = np.random.default_rng(126)
    z = rng.normal(size=(500, 3))
    z[:, 1] = z[:, 0] + z[:, 1] * .1
    model = AdaptiveLocalEvidence.fit(z[:350])
    for full, short in zip(model.scores(z[350:]), model.scores(z[350:420]), strict=True):
        np.testing.assert_allclose(full[:70], short, atol=1e-12, rtol=1e-12)
    constant = AdaptiveLocalEvidence.fit(np.ones((200, 3)))
    for score in constant.scores(np.ones((10, 3))):
        np.testing.assert_array_equal(score, np.zeros(10))
    with pytest.raises(ValueError):
        model.scores(np.ones((10, 4)))
    with pytest.raises(ValueError):
        model.scores(np.full((10, 3), np.inf))
