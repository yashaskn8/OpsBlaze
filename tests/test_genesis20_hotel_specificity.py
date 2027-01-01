import unittest

import numpy as np
from scripts.genesis20_hotel_pressure import FEATURES
from scripts.genesis20_hotel_specificity import controls


class NoncolocatedControlChecks(unittest.TestCase):
    def test_matching_uses_preincident_activity_and_not_score(self):
        x = np.ones((5, len(FEATURES), 5))
        x[0, FEATURES.index("instructions")] = 100
        x[1, FEATURES.index("instructions")] = 100
        y = np.array([True, False, False, False, False])
        self.assertEqual(
            controls(x, y, np.array([9.0, 3.0, 900.0, 900.0, 900.0])), (9.0, 3.0)
        )

    def test_tied_optima_are_permutation_equivariant(self):
        ref = np.ones((6, len(FEATURES), 5))
        y = np.array([True, True, False, False, False, False])
        d = np.array([3.0, 9.0, 0.0, 2.0, 8.0, 10.0])
        self.assertEqual(controls(ref, y, d), (6.0, 5.0))
        q = [5, 2, 1, 4, 0, 3]
        self.assertEqual(controls(ref[q], y[q], d[q]), (6.0, 5.0))

    def test_missing_control_score_does_not_force_a_better_match(self):
        x = np.ones((5, len(FEATURES), 5))
        x[:2, FEATURES.index("instructions")] = 100
        self.assertIsNone(
            controls(
                x,
                np.array([1, 0, 0, 0, 0], dtype=bool),
                np.array([9.0, np.nan, 4.0, 3.0, 2.0]),
            )
        )

    def test_three_victims_not_within_declared_domain(self):
        with self.assertRaises(ValueError):
            controls(
                np.ones((6, len(FEATURES), 5)),
                np.array([1, 1, 1, 0, 0, 0], dtype=bool),
                np.zeros(6),
            )
