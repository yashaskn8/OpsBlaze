import unittest

import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts.genesis24_model_hazard import (
    TailDistribution,
    augment,
    build_reference,
    common_tree_hazards,
    native_hazards,
    forecast,
    qualify_optimizer,
)


class ModelHazardContract(unittest.TestCase):
    def test_tied_empirical_tails_not_false_extreme(self):
        t = TailDistribution.fit(np.array([0, 0, 0, 1, 2, 2, 8], np.float32))
        vals = np.array([-1, 0, 2, 9], np.float32)
        self.assertTrue(
            np.allclose(t.tails(vals), -np.log10(np.array([8, 8, 4, 1]) / 8))
        )
        self.assertTrue(
            np.allclose(
                t.tails(vals, lower=True), -np.log10(np.array([1, 4, 7, 8]) / 8)
            )
        )

    def test_pooled_unseen_and_missing_keep_reference_frozen(self):
        rng = np.random.default_rng(140)
        x = np.zeros((1300, 79), np.float32)
        x[:, 0] = rng.integers(0, 20, len(x))
        md = np.r_[np.zeros(1200, np.int32), np.ones(100, np.int32)]
        y = np.zeros(len(x), np.int8)
        y[0] = 1
        ref = build_reference(x, y, md, ["a", "rare"])
        identity = ref.digest()
        q = x[:3].copy()
        q[0, 11] = 1
        z = augment(q, np.array([0, 1, -1]), ref)
        self.assertEqual(ref.retained.tolist(), [0])
        self.assertTrue(np.isnan(z[0, 79]))
        self.assertEqual(z[0, 90], 0)
        self.assertTrue(np.isnan(z[1, 90]))
        self.assertEqual(z[1, 79], ref.global_tails[0].tails(q[1:2, 0])[0])
        self.assertEqual(z[2, 79], ref.global_tails[0].tails(q[2:3, 0])[0])
        self.assertEqual(ref.digest(), identity)

    def fit_probe(self, cat):
        rng = np.random.default_rng(341 + cat)
        n = 2400
        s = 91 if cat else 79
        x = rng.normal(size=(n, s)).astype(np.float32)
        x[:, 78] = rng.integers(1, 4, n)
        y = ((x[:, 78] > 1) & (x[:, 0] > 0)).astype(np.int8)
        if cat:
            x[:, 89:] = rng.integers(0, 4, (n, 2))
            y = np.where(x[:, 89] == 3, 1, y)
            mask = np.zeros(s, bool)
            mask[89:] = True
        else:
            mask = None
        m = HistGradientBoostingClassifier(
            max_iter=25, max_depth=4, random_state=43, categorical_features=mask
        ).fit(x, y)
        q = x[:141].copy()
        if cat:
            q[:5, 90] = 99
            q[5:10, 89] = np.nan
        return m, q

    def assert_optimizer_contract(self, m, q):
        native = native_hazards(m, q)
        if sklearn.__version__ != "1.8.0":
            with self.assertRaises(ValueError):
                common_tree_hazards(m, q)
            self.assertFalse(qualify_optimizer(m, q)["enabled"])
            from scripts.genesis23_survival import corrected_cumulative

            self.assertTrue(
                np.array_equal(
                    forecast(m, q, False),
                    corrected_cumulative(native).astype(np.float32),
                )
            )
            return
        a, dep = common_tree_hazards(m, q)
        self.assertGreater(dep, 0)
        self.assertTrue(np.array_equal(a, native))
        self.assertTrue(qualify_optimizer(m, q)["enabled"])

    def test_shared_tree_exact_plain_hazard(self):
        self.assert_optimizer_contract(*self.fit_probe(False))

    def test_shared_tree_exact_remapped_categoricals_and_unseen_categories(self):
        self.assert_optimizer_contract(*self.fit_probe(True))

    def test_positive_training_rows_cannot_shape_negative_tail_reference(self):
        rng = np.random.default_rng(180)
        n = 1600
        x = np.zeros((n, 79), np.float32)
        x[:, 0] = rng.integers(0, 100, n)
        y = np.zeros(n, np.int8)
        y[::10] = 1
        md = np.zeros(n, np.int32)
        a = build_reference(x, y, md, ["common"])
        x[y == 1, :11] = 1000000
        b = build_reference(x, y, md, ["common"])
        self.assertEqual(a.digest(), b.digest())
