"""Algorithm invariants, not accuracy estimates."""
import unittest

import numpy as np

from backend.evaluation.multivariate_residual import (
    fit_multivariate_residual,
    operating_point,
    scalar_bridge,
)
from scripts.run_omega_xiv_skab import load, split_ids


class TestMultivariateResidual(unittest.TestCase):
    def setUp(self):
        self.x = np.random.default_rng(61).normal(size=(200, 4))
        self.normal = np.ones(200, dtype=bool)
        self.model = fit_multivariate_residual([(self.x, self.normal)])

    def test_prefix_and_channel_permutation_invariance(self):
        for end in (10, 48, 49, 133):
            np.testing.assert_allclose(self.model.scores(self.x)[:end], self.model.scores(self.x[:end]))
        order = [3, 2, 0, 1]
        model = fit_multivariate_residual([(self.x[:, order], self.normal)])
        np.testing.assert_allclose(model.scores(self.x[:, order]), self.model.scores(self.x))
        self.assertTrue(np.all(self.model.scores(self.x)[:48] == 0))

    def test_faulted_fit_rows_never_join_normal_pairs(self):
        mask = self.normal.copy()
        mask[64:100] = False
        changed = self.x.copy()
        changed[~mask] += 10000
        a, b = (fit_multivariate_residual([(x, mask)]) for x in (self.x, changed))
        np.testing.assert_allclose(a.scores(self.x), b.scores(self.x))
        mask[:48] = False
        with self.assertRaises(ValueError):
            fit_multivariate_residual([(self.x, mask)])

    def test_shape_and_finite_budgets(self):
        for bad in (np.full_like(self.x, np.inf), self.x[:, 1:2], self.normal[:, None],
                    np.empty((50001, 2)), self.x.astype(str)):
            with self.assertRaises(ValueError):
                self.model.scores(bad)
        with self.assertRaises(ValueError):
            self.model.scores(self.x[:, 1:])
        with self.assertRaises(ValueError):
            fit_multivariate_residual([(self.x, self.normal.astype(int))])
        for array in vars(self.model).values():
            self.assertFalse(array.flags.writeable)

    def test_singular_constant_channels_and_scalar_baseline(self):
        x = np.ones((200, 4))
        model = fit_multivariate_residual([(x, self.normal)])
        self.assertFalse(model.scores(x).any())
        self.assertFalse(scalar_bridge(x).any())

    def test_calibration_ties_match_brute_force_without_warmup_alerts(self):
        for seed in range(12):
            rng = np.random.default_rng(seed)
            scores = rng.integers(0, 20, 400)
            truth = rng.uniform(size=400) < .25
            pairs = [(0., float('inf'))]
            for t in np.unique(scores[scores > 0]):
                pred = scores >= t
                if (pred & ~truth).sum() * 20 <= (~truth).sum():
                    pairs.append((2 * (pred & truth).sum() / (pred.sum() + truth.sum()), t))
            self.assertEqual(operating_point(scores, truth), max(pairs)[1])

    def test_source_groups_and_no_held_label_entrypoint(self):
        a, b, c = map(set, split_ids())
        self.assertEqual((len(a), len(b), len(c)), (13, 8, 14))
        self.assertFalse(a & b or a & c or b & c)
        with self.assertRaisesRegex(ValueError, "held labels"):
            load(None, "other/1.csv", labels=True)
