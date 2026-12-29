"""Mathematical controls only: no field source or held target values."""

import unittest

import numpy as np

from scripts import genesis5_harmonic_state as model


class TestCausalHarmonicForecast(unittest.TestCase):
    def test_every_issued_path_is_prefix_only(self):
        values = np.random.default_rng(4110).uniform(1., 10., 500)
        points, scales = model._filtered_paths(values)
        for cut in (24, 25, 100, 349, 350, 499):
            changed = values.copy()
            changed[cut:] *= 1000
            after, after_scale = model._filtered_paths(changed)
            before, before_scale = model._filtered_paths(values[:cut])
            rows = cut - model.INITIAL + 1
            np.testing.assert_array_equal(after[:rows], points[:rows])
            np.testing.assert_array_equal(after_scale[:rows], scales[:rows])
            np.testing.assert_array_equal(before, points[:rows])
            np.testing.assert_array_equal(before_scale, scales[:rows])

    def test_state_geometry_and_shared_read_only_weights(self):
        transition, observe, gains, ahead = model._geometry()
        for a, b in zip((transition, observe, gains, ahead),
                        (model._TRANSITION, model._OBSERVE, model._GAINS, model._AHEAD)):
            self.assertFalse(b.flags.writeable)
            np.testing.assert_array_equal(a, b)
            self.assertTrue(np.isfinite(b).all())
        self.assertEqual(gains.shape, (476, 24))
        for i, h in enumerate(model.HORIZONS):
            np.testing.assert_allclose(ahead[i], observe @ np.linalg.matrix_power(transition, h))
        for i in range(len(model.FREQUENCIES)):
            j = 2 + 2*i
            np.testing.assert_allclose(transition[j:j+2, j:j+2].T @ transition[j:j+2, j:j+2],
                                       np.eye(2), atol=1e-15)

    def test_no_mutation_and_extreme_output_order(self):
        series = [
            np.arange(500, dtype=float),
            np.resize([0., np.finfo(float).max, 1e-308, 2.], 500),
            np.resize([1e-100, 2e-100, 0.], 500),
        ]
        for sample in series:
            orig = sample.copy()
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                first = model.forecast(sample)
                same = model.forecast(sample.tolist())
            self.assertEqual(first, same)
            np.testing.assert_array_equal(sample, orig)
            self.assertEqual(tuple(first), model.HORIZONS)
            for p, lo, hi in first.values():
                self.assertTrue(0 <= lo <= p <= hi and np.isfinite(hi))
        for constant in (0., 4., np.finfo(float).max, 5e-324):
            self.assertEqual(model.forecast([constant]*500),
                             {h: (constant,)*3 for h in model.HORIZONS})

    def test_exact_roster_and_missing_observation_rejection(self):
        bad = ([], [0.]*499, [0.]*501, [False]*500, [np.nan]*500,
               [0.]*499+[None], [-1.]*500, [float("inf")]*500, [10**600]*500,
               np.zeros((500, 1)), np.zeros(500, dtype=bool))
        for sample in bad:
            with self.assertRaises(ValueError):
                model.forecast(sample)
