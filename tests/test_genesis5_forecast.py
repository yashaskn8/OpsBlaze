"""Numerical and information-boundary controls; fixtures are not field accuracy evidence."""

import unittest

import numpy as np

from scripts import genesis4_forecast as dense
from scripts import genesis5_forecast as compact


class TestCompactForecast(unittest.TestCase):
    def test_every_recursive_forecast_equals_independent_matured_fit(self):
        for h in compact.HORIZONS:
            rng = np.random.default_rng(2409)
            # Duplicate columns exercise a rank-deficient unregularized design.
            x = rng.normal(size=(332, 9))
            x[:, 7:] = x[:, :2]
            y = rng.normal(size=len(x) - h)
            got = compact._ridge(x, y, h)
            origins = [*range(len(y) - 144, len(y)), len(x) - 1]
            for origin, prediction in zip(origins, got, strict=True):
                with self.subTest(horizon=h, origin=origin):
                    count = origin - h + 1
                    train = x[:count]
                    want = np.linalg.solve(train.T @ train + 4 * np.eye(9), train.T @ y[:count])
                    self.assertAlmostEqual(prediction, x[origin] @ want, delta=3e-12)

    def test_future_labels_cannot_change_an_earlier_prediction_in_same_block(self):
        for h in compact.HORIZONS:
            rng = np.random.default_rng(4571)
            x = rng.normal(size=(332, 6))
            y = rng.normal(size=len(x) - h)
            start = len(y) - 144 - h
            for cut in (1, 23, 24, 25, 143):
                with self.subTest(horizon=h, boundary=cut):
                    other = y.copy()
                    other[start + cut:] += 30
                    got = compact._ridge(x, y, h)
                    altered = compact._ridge(x, other, h)
                    np.testing.assert_allclose(altered[:cut], got[:cut], rtol=0, atol=1e-12)
                    self.assertFalse(np.allclose(altered[cut:], got[cut:]))

    def test_sparse_extreme_ties_and_state_independence(self):
        rng = np.random.default_rng(1403)
        for a in (rng.gamma(2, 3, 500), rng.integers(0, 3, size=500),
                  np.resize([0., np.finfo(float).max, 1e-308, 2.], 500)):
            original = a.copy()
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                got = compact.forecast(a)
                expected = dense.forecast(a)
            for h, (point, low, high) in got.items():
                self.assertTrue(np.isfinite(high) and 0 <= low <= point <= high)
                denominator = a.max()
                np.testing.assert_allclose(np.array(got[h])/denominator,
                                           np.array(expected[h])/denominator, rtol=0, atol=1e-11)
            np.testing.assert_array_equal(original, a)
            self.assertEqual(compact.forecast(a), got)

    def test_only_fully_observed_numeric_bounded_histories(self):
        for series in ([1.] * 499, [0.] * 501, [False] * 500, [0.] * 499 + [None],
                       [1.] * 499 + [np.inf]):
            with self.assertRaises(ValueError):
                compact.forecast(series)
