import unittest

import numpy as np

from backend.evaluation.normal_subspace import NormalSubspace


class TestNormalSubspace(unittest.TestCase):
    def test_causal_and_channel_relabel_invariants_on_multiple_normal_regimes(self):
        for seed in range(5):
            rng = np.random.default_rng(seed)
            fit = rng.normal(size=(250, 10)) @ rng.normal(size=(10, 10))
            x = rng.normal(size=(70, 10))
            model = NormalSubspace.fit(fit)
            expected = model.scores(x)
            for n in (1, 2, 17, 69):
                np.testing.assert_allclose(model.scores(x[:n]), expected[:n], atol=1e-12)
            order = rng.permutation(x.shape[1])
            other = NormalSubspace.fit(fit[:, order]).scores(x[:, order])
            np.testing.assert_allclose(other, expected, atol=1e-10)
            self.assertTrue(np.isfinite(expected).all() and (expected >= 0).all())

    def test_flat_rank_deficiency_coherent_ties_and_mutable_caller(self):
        raw = np.ones((100, 3))
        model = NormalSubspace.fit(raw)
        self.assertEqual(model.basis.shape, (3, 0))
        self.assertFalse(model.scores(raw).any())
        raw[:, 0] += 7
        self.assertGreater(model.scores(raw)[-1, 1], 0)
        for v in vars(model).values():
            self.assertFalse(v.flags.writeable)
        basis = np.vstack([np.eye(9), -np.eye(9)] * 4)
        self.assertEqual(NormalSubspace.fit(basis).basis.shape[1], 9)

    def test_missing_clockless_nonfinite_and_budget_boundary(self):
        with self.assertRaises(ValueError):
            NormalSubspace.fit(np.ones((1, 3)))
        model = NormalSubspace.fit(np.ones((20, 3)))
        for x in (np.ones((1, 4)), np.full((10, 3), np.nan), np.full((1, 3), np.inf),
                  np.ones((50001, 3)), np.ones((5, 3), dtype=bool)):
            with self.assertRaises(ValueError):
                model.scores(x)

    def test_invalid_source_never_publishes_or_clobbers_a_prediction_directory(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from scripts.predict_omega_xiv_smd_subspace import run
        with TemporaryDirectory() as td:
            root = Path(td)
            out = root / "predictions"
            with self.assertRaises(ValueError):
                run(root, out)
            self.assertFalse(out.exists())
            out.mkdir()
            with self.assertRaises(FileExistsError):
                run(root, out)
