import unittest

import numpy as np
from scripts.genesis20_hotel_pressure import features, fit, ranks, score, select


class PressureChecks(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(73)
        self.r = np.exp(self.rng.normal(size=(12, 20, 13)))

    def test_permutation_equivariance(self):
        x = self.r * self.rng.uniform(0.4, 2, self.r.shape)
        p = self.rng.permutation(12)
        a = features(self.r, x)
        b = features(self.r[p], x[p])
        for before, after in zip(a, b, strict=True):
            np.testing.assert_allclose(before[p], after)

    def test_pressure_direction_and_service_ties(self):
        x = self.r.copy()
        x[0, 0] *= 0.3
        x[0, 4] *= 2
        m, _v, _ = features(self.r, x)
        self.assertEqual(m[0, 0], 1)
        self.assertEqual(m[0, 4], 1)
        np.testing.assert_allclose(m[1:, 0], -1 / 11)

    def test_idle_not_an_infinite_cost(self):
        a = np.zeros((10, 20, 13))
        m, _valid, s = features(a, a)
        np.testing.assert_array_equal(m, 0)
        self.assertFalse(select(s, -1).any())

    def test_missing_read_is_not_support(self):
        x = self.r.copy()
        x[0] = np.nan
        x[1, :, 0:8] = np.inf
        m, v, h = features(self.r, x)
        self.assertFalse(v[:2].any())
        self.assertTrue(np.isnan(h[:2]).all())
        self.assertTrue(np.isnan(score(m, v, np.ones(60))[:2]).all())
        self.assertFalse(select(np.array([np.nan, 1, np.inf, -np.inf]), 0).any())

    def test_layout_balanced_training(self):
        rows = []
        for i in range(3):
            f = self.rng.normal(size=(12, 60))
            y = self.rng.permutation(12) < 2
            rows.append((f, np.ones(12, dtype=bool), y, str(i)))
        np.testing.assert_allclose(fit(rows), fit(rows + [rows[0]] * 10), atol=1e-12)

    def test_fit_rejects_empty_training(self):
        with self.assertRaises(ValueError):
            fit([])
        with self.assertRaises(ValueError):
            features(self.r[:, :19], self.r)

    def test_compositional_unit_scaling(self):
        x = self.r * self.rng.uniform(0.1, 2, self.r.shape)
        m = features(self.r, x)[0]
        units = self.rng.uniform(0.3, 4, (1, 20, 1))
        np.testing.assert_allclose(m, features(self.r * units, x * units)[0])

    def test_null_nonfinite_and_tie_midrank(self):
        s = ranks(
            np.array([[1.0, np.nan], [1.0, np.nan], [2.0, np.nan], [3.0, np.nan]])
        )
        np.testing.assert_allclose(s[:, 0], [-2 / 3, -2 / 3, 1 / 3, 1])
        self.assertTrue(np.isnan(s[:, 1]).all())


if __name__ == "__main__":
    unittest.main()
