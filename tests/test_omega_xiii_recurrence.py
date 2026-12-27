"""Causality, invariance and contextual forecasting contracts."""

from __future__ import annotations

import numpy as np
import pytest

from backend.evaluation.causal_recurrence import recurrence_features


def test_features_are_exactly_prefix_invariant_and_ignore_future_mutation():
    rng = np.random.default_rng(73)
    x = np.cumsum(rng.normal(size=700))
    full = recurrence_features(x)
    for k in (1, 36, 37, 38, 39, 73, 511, 512, 513, 689):
        np.testing.assert_array_equal(recurrence_features(x[:k]), full[:k])
    x[550:] = 9e90
    np.testing.assert_array_equal(recurrence_features(x)[:550], full[:550])


def test_known_repeating_step_is_ordinary_but_new_step_is_surprising():
    x = np.tile(np.r_[np.zeros(24), np.ones(24) * 10], 12)
    regular = recurrence_features(x)
    index = 10 * 48 + 24
    assert regular[index, 0] == 1
    assert regular[index, 3] == 0
    x[index] = 100
    novel = recurrence_features(x)
    # Current observation cannot alter context distances.
    np.testing.assert_array_equal(regular[index, :3], novel[index, :3])
    assert novel[index, 3] > 5
    assert novel[index, 4] > 5
    assert novel[index, 6] == 1


def test_constant_stream_ties_are_neutral_and_affine_units_do_not_change_evidence():
    flat = recurrence_features(np.full(200, -100.0))
    assert np.all(flat[:, 1:] == 0)
    x = np.cumsum(np.random.default_rng(411).integers(-4, 5, size=256)).astype(float)
    np.testing.assert_allclose(
        recurrence_features(x), recurrence_features(x * 8 + 512), rtol=1e-12, atol=1e-12
    )


@pytest.mark.parametrize(
    "bad", [[], [True], ["1"], [[1]], [np.inf], [1e101], np.zeros(500001)]
)
def test_invalid_or_unbounded_inputs_fail_closed(bad):
    with pytest.raises(ValueError):
        recurrence_features(bad)


def test_extreme_finite_values_do_not_overflow():
    x = np.r_[np.zeros(80), np.tile([-1e100, 1e100, 1e-200, 0.0], 100)]
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        z = recurrence_features(x)
    assert np.isfinite(z).all()
    assert np.max(z[:, 3:6]) <= 30.0 + 1e-12
