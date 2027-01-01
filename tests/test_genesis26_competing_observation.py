import unittest

import numpy as np

from scripts.genesis23_survival import strict_cohort
from scripts.genesis26_competing_observation import (
    incidence,
    observed_gap_truth,
    observation_periods,
    sampled_hazard,
)


class CompetingRiskContract(unittest.TestCase):
    def d(self):
        # Device0 observed day0, missing day1, returns day2 and fails day3.
        # Device1 ends after day3; panel day3 is not a missing day.
        # Device2 changes model at day1, which discontinues the prior epoch.
        return {
            "sn": np.array([0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2], np.int32),
            "day": np.array([0, 2, 3, 0, 1, 2, 3, 0, 1, 2, 3], np.int16),
            "model": np.array([0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1], np.int32),
            "failure": np.array([0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0], np.int8),
            "days": 4,
        }

    def test_observed_failure_after_gap_remains_positive_original_endpoint(self):
        d = self.d()
        pop = strict_cohort(d)
        gap = observed_gap_truth(d, pop["rows"])
        self.assertEqual(pop["rows"].tolist(), [0, 3, 7])
        self.assertEqual(pop["target"].tolist(), [1, 0, -1])
        self.assertEqual(gap.tolist(), [True, False, True])

    def test_first_gap_failure_and_administrative_stop(self):
        d = self.d()
        (r, k, y), meta = observation_periods(d, sampling=1)
        obs = set(zip(r.tolist(), k.tolist(), y.tolist()))
        self.assertIn((0, 1, 1), obs)
        self.assertNotIn((0, 2, 0), obs)
        self.assertIn((1, 1, 0), obs)  # observed first failure
        self.assertIn((7, 1, 1), obs)  # identity discontinuity
        self.assertNotIn((6, 1, 1), obs)  # record at admin endpoint
        self.assertEqual(sum(q["first_gap"] for q in meta), 2)
        self.assertEqual(sum(q["observed_failure"] for q in meta), 1)

    def test_case_control_gap_sample_retains_all_positives(self):
        (r, k, y), _ = observation_periods(self.d(), sampling=0.00001, seed=1)
        self.assertEqual(
            set(zip(r[y == 1].tolist(), k[y == 1].tolist())), {(0, 1), (7, 1)}
        )

    def test_probability_mass_and_zero_gap_limit(self):
        f = np.array(
            [[0.1, 0.2, 0.3], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0, 0, 0]], float
        )
        g = np.array(
            [[0.2, 0.1, 0.3], [0.0, 0.5, 0.0], [1.0, 0.0, 0.0], [0.4, 0.5, 0.6]], float
        )
        hit, leave, s = incidence(f, g)
        self.assertTrue(np.allclose(hit + leave + s, 1))
        self.assertAlmostEqual(
            hit[0],
            0.8 * 0.1 + 0.8 * 0.9 * 0.9 * 0.2 + 0.8 * 0.9 * 0.9 * 0.8 * 0.7 * 0.3,
        )
        self.assertEqual((hit[2], leave[2], s[2]), (0, 1, 0))
        z, _, _ = incidence(f, np.zeros_like(f))
        self.assertTrue(np.allclose(z, 1 - np.prod(1 - f, axis=1)))
        sample = f / (f + 0.025 * (1 - f))
        self.assertTrue(np.allclose(sampled_hazard(sample), f))
        with self.assertRaises(ValueError):
            incidence(f, g + 1)
