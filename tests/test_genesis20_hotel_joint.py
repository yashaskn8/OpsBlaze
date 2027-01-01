import itertools
import unittest

import numpy as np
from scripts.genesis20_hotel_joint import choose, fit, hypotheses


class JointHypothesisTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(42)
        self.ref = np.exp(rng.normal(size=(9, 20, 9)))
        self.x = self.ref * np.exp(rng.normal(size=(9, 20, 9)))
        self.base = rng.normal(size=60)
        self.w = rng.normal(size=10)

    def test_all_null_single_pair_sets_present(self):
        hs, table = hypotheses(self.ref, self.x, self.base)
        expected = {(), *((i,) for i in range(9)), *itertools.combinations(range(9), 2)}
        self.assertEqual(set(hs), expected)
        self.assertEqual(table.shape, (46, 10))

    def test_identity_permutation_equivariance(self):
        permutation = np.random.default_rng(6).permutation(9)
        a = choose(self.ref, self.x, self.base, self.w)
        b = choose(self.ref[permutation], self.x[permutation], self.base, self.w)
        self.assertIsNotNone(a["selected"])
        self.assertEqual(a["selected"], tuple(sorted(permutation[list(b["selected"])])))
        self.assertEqual(a["top1"], permutation[b["top1"]])

    def test_unverified_reference_abstains(self):
        self.assertIsNone(
            choose(self.ref, self.x, self.base, self.w, reference_verified=False)[
                "selected"
            ]
        )

    def test_missing_candidate_not_removed(self):
        cur = self.x.copy()
        cur[1] = np.nan
        self.assertIsNone(hypotheses(self.ref, cur, self.base))
        # Small missing fraction preserves row population; not a certificate.
        cur = self.x.copy()
        cur[1, 4, 2] = np.nan
        hs, _ = hypotheses(self.ref, cur, self.base)
        self.assertIn((1,), hs)

    def test_equal_utility_does_not_pick_arbitrary_pair(self):
        a = choose(self.ref, self.x, self.base, np.zeros(10))
        self.assertIsNone(a["selected"])
        self.assertIsNone(a["top1"])

    def test_layout_repetition_not_extra_training_weight(self):
        rng = np.random.default_rng(54)
        rows = [(rng.normal(size=(17, 10)), 0, str(i)) for i in range(4)]
        np.testing.assert_allclose(fit(rows), fit(rows + [rows[0]] * 7), atol=1e-8)


if __name__ == "__main__":
    unittest.main()
