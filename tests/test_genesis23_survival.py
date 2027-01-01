import unittest

import numpy as np

from scripts.genesis18_backblaze_fit import cohort
from scripts.genesis23_survival import (
    corrected_cumulative,
    covariates,
    periods,
    strict_cohort,
)


class SurvivalContract(unittest.TestCase):
    def test_exact_partial_observation_risk_sets(self):
        d = {
            "sn": np.array([0] * 6 + [1] * 3, np.int32),
            "day": np.array([0, 1, 2, 4, 5, 6, 0, 1, 2], np.int16),
            "model": np.zeros(9, np.int32),
            "failure": np.array([0, 0, 0, 0, 1, 0, 0, 0, 0], np.int8),
        }
        (row, k, y), stats = periods(d, sampling=1)
        self.assertEqual(
            set(zip(row.tolist(), k.tolist(), y.tolist())),
            {
                (0, 1, 0),
                (0, 2, 0),
                (1, 1, 0),
                (3, 1, 1),
                (6, 1, 0),
                (6, 2, 0),
                (7, 1, 0),
            },
        )
        self.assertEqual([r["observed_periods"] for r in stats], [5, 2, 0])
        self.assertEqual([r["observed_failures"] for r in stats], [1, 0, 0])

    def test_all_positive_retained_even_under_negative_thinning(self):
        d = {
            "sn": np.array([0] * 7, np.int32),
            "day": np.arange(7, dtype=np.int16),
            "model": np.zeros(7, np.int32),
            "failure": np.array([0, 0, 0, 0, 0, 1, 0], np.int8),
        }
        (row, k, y), _ = periods(d, sampling=0.0001, seed=42)
        self.assertEqual(
            set(zip(row[y == 1].tolist(), k[y == 1].tolist())), {(4, 1), (3, 2), (2, 3)}
        )

    def test_sample_odds_and_survival_product_exact(self):
        h = np.array([[0.1, 0.2, 0.3], [0, 0, 0], [0.01, 0.01, 0.01]])
        oversampled = h / (h + 0.025 * (1 - h))
        out = corrected_cumulative(oversampled, 0.025)
        self.assertTrue(
            np.allclose(out, 1 - np.prod(1 - h, axis=1), rtol=1e-13, atol=1e-13)
        )
        with self.assertRaises(ValueError):
            corrected_cumulative([[1.1, 0, 0]])

    def test_features_only_use_bounded_past(self):
        n = 20
        d = {
            "sn": np.zeros(n, np.int32),
            "day": np.arange(n, dtype=np.int16),
            "model": np.zeros(n, np.int32),
            "raw": np.zeros((n, 11), np.float32),
            "cap": np.ones(n, np.int32),
        }
        d["raw"][:, 0] = np.arange(n)
        a = covariates(d, np.array([12]))
        self.assertEqual(a.shape, (1, 78))
        d["raw"][:5] = 99999
        d["raw"][13:] = 99999
        b = covariates(d, np.array([12]))
        self.assertTrue(np.array_equal(a, b))

    def test_end_of_array_gap_is_censored_not_healthy(self):
        d = {
            "sn": np.array([0, 0, 0], np.int32),
            "day": np.array([0, 2, 3], np.int16),
            "model": np.zeros(3, np.int32),
            "failure": np.zeros(3, np.int8),
            "days": 7,
        }
        # The older helper's clamped final row can mimic three complete days.
        self.assertEqual(cohort(d, 3)["target"][0], 0)
        self.assertEqual(strict_cohort(d)["target"][0], -1)
        (r, k, y), _ = periods(d, sampling=1)
        self.assertEqual(set(zip(r.tolist(), k.tolist(), y.tolist())), {(1, 1, 0)})
