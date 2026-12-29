"""Synthetic checks for the fixed-window, stateless forecast."""

import math

import numpy as np
import pytest

from scripts.genesis3_window import HORIZONS, _path, _ridge, forecast


@pytest.mark.parametrize("length", [0, 499, 501])
def test_exact_length(length):
    with pytest.raises(ValueError):
        forecast([1] * length)


@pytest.mark.parametrize("bad", [None, True, "2", -1, math.nan, math.inf, 10**500])
def test_only_finite_nonnegative_numbers(bad):
    with pytest.raises(ValueError):
        forecast([2.0] * 499 + [bad])


def test_constant_and_request_isolation():
    values = [42.0] * 500
    expected = {h: (42.0, 42.0, 42.0) for h in (1, 3, 6)}
    assert forecast(values) == expected
    assert forecast(np.zeros(500)) == {h: (0.0, 0.0, 0.0) for h in expected}
    assert forecast(tuple(values)) == expected
    assert values == [42.0] * 500


def test_numeric_scalars_and_array_shape():
    for value in (np.int64(1), np.float32(3), 5e-324):
        assert forecast([value] * 500)[6] == (value, value, value)
    for invalid in (np.array(0), np.ones((500, 1)), np.zeros(500, dtype=bool)):
        with pytest.raises(ValueError):
            forecast(invalid)


@pytest.mark.parametrize("h", [1, 3, 6])
def test_batch_fit_matches_independent_prefix_solutions(h):
    rng = np.random.default_rng(82)
    x = rng.normal(size=(332, 8))
    y = rng.normal(size=332 - h)
    predictions = _ridge(x, y, h)
    for index, origin in enumerate([*range(len(y) - 144, len(y)), len(x) - 1]):
        count = origin - h + 1
        design = x[:count]
        coef = np.linalg.solve(design.T @ design + 4 * np.eye(8), design.T @ y[:count])
        assert predictions[index] == pytest.approx(x[origin] @ coef, abs=1e-10)


@pytest.mark.parametrize("h", [1, 3, 6])
def test_future_observations_do_not_affect_historical_points_or_scale(h):
    values = np.random.default_rng(33).uniform(10, 70, size=500)
    points, scale = _path(values, h)
    # First 144 points forecast target slots 356..499, the last is live.
    values[411:] = 1e8
    changed, changed_scale = _path(values, h)
    count = 411 + h - 356
    np.testing.assert_allclose(changed[:count], points[:count], atol=1e-10)
    np.testing.assert_allclose(changed_scale[:count], scale[:count], atol=1e-10)


def test_daily_and_weekly_signal_with_noise_and_trend():
    t = np.arange(500 + 7 * 24 + 6)
    y = 90 + t / 50 + 20 * np.sin(2 * np.pi * t / 24) + 9 * (t // 24 % 7 < 5)
    y += np.random.default_rng(443).normal(size=t.shape)
    for h in HORIZONS:
        absolute, naive, covered = [], [], []
        for origin in range(500, 500 + 7 * 24, 3):
            point, lo, hi = forecast(y[origin - 500 : origin])[h]
            target = origin + h - 1
            absolute.append(abs(point - y[target]))
            naive.append(abs(y[target - 24] - y[target]))
            covered.append(lo <= y[target] <= hi)
        assert sum(absolute) < sum(naive)
        assert 0.70 <= np.mean(covered) <= 1.0


@pytest.mark.parametrize("size", [1e-100, 1.0, 1e100, 1e308])
def test_ordered_bounds_for_spikes_zero_runs_and_extremes(size):
    for values in ([0] * 499 + [size], [size, 0, 0, 0, 0] * 100, [size] * 500):
        out = forecast(values)
        assert tuple(out) == HORIZONS == (1, 3, 6)
        for p, lo, hi in out.values():
            assert 0 <= lo <= p <= hi and math.isfinite(hi)
