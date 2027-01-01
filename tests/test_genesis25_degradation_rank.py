import unittest

import numpy as np

from scripts.genesis25_degradation_rank import (
    degradation,
    gradients,
    hard_pools,
    paired_training,
    train_ranker,
)


class DegradationContract(unittest.TestCase):
    def example(self):
        n = 20
        d = {
            "sn": np.zeros(n, np.int32),
            "day": np.arange(n, dtype=np.int16),
            "model": np.zeros(n, np.int32),
            "raw": np.zeros((n, 11), np.float32),
            "cap": np.ones(n, np.int32),
            "failure": np.zeros(n, np.int8),
            "days": n,
        }
        d["raw"][:, 0] = np.arange(n)
        return d

    def test_only_bounded_past_and_epoch_history(self):
        d = self.example()
        a = degradation(d, [12])
        self.assertEqual(a.shape, (1, 89))
        d["raw"][:5] = 999999
        d["raw"][13:] = 999999
        b = degradation(d, [12])
        self.assertTrue(np.array_equal(a, b))
        d["model"][12:] = 1
        cut = degradation(d, [12])
        selected = {2, 3, 4, 5, 6, 7, 8, 9, 10, 11}
        self.assertTrue(all(cut[0, i] == 0 for i in selected))

    def test_onset_reset_static_missing_distinct(self):
        d = self.example()
        d["raw"][:, 0] = 0
        d["raw"][3:] = 20
        born = degradation(d, [3])[0, :12]
        stable = degradation(d, [4])[0, :12]
        self.assertGreater(born[3], 0)
        self.assertEqual(born[9], 1)
        self.assertEqual(stable[3], 0)
        self.assertEqual(stable[9], 0)
        d["raw"][5, 0] = 2
        reset = degradation(d, [5])[0, :12]
        self.assertEqual(reset[10], 1)
        self.assertEqual(reset[3], 0)
        d["raw"][6, 0] = -1
        missing = degradation(d, [6])[0, :12]
        self.assertEqual(missing[1], 1)
        self.assertEqual(missing[2], 0)
        self.assertEqual(missing[11], 0)

    def test_paired_gradient_against_numerical_derivative(self):
        rng = np.random.default_rng(25)
        p = rng.normal(size=(6, 3))
        n = rng.normal(size=(6, 3))
        w = rng.uniform(0.5, 2, 6)
        params = [
            rng.normal(size=(3, 2)) * 0.2,
            rng.normal(size=2) * 0.2,
            rng.normal(size=2) * 0.2,
        ]
        _, g = gradients(p, n, w, params)
        for j, v in enumerate(params):
            for ix in np.ndindex(v.shape):
                old = v[ix]
                v[ix] = old + 1e-6
                hi = gradients(p, n, w, params)[0]
                v[ix] = old - 1e-6
                lo = gradients(p, n, w, params)[0]
                v[ix] = old
                self.assertAlmostEqual(g[j][ix], (hi - lo) / 2e-6, places=7)

    def test_deterministic_pairwise_learning_on_toy_controls(self):
        rng = np.random.default_rng(225)
        p = rng.normal(size=(500, 4)).astype(np.float32)
        n = rng.normal(size=(500, 4)).astype(np.float32)
        p[:, 0] += 2
        n[:, 0] -= 2
        w = np.ones(len(p), np.float32)
        m, a = train_ranker(p, n, w, steps=200)
        q, b = train_ranker(p, n, w, steps=200)
        self.assertLess(a["final_pair_loss"], a["initial_pair_loss"])
        self.assertGreater(a["fitted_pair_ordering"], 0.94)
        self.assertEqual(m.digest(), q.digest())

    def test_risk_pairs_per_event_and_same_day_verified_subsets(self):
        n = 12
        days = 8
        d = {
            "sn": np.repeat(np.arange(n), days).astype(np.int32),
            "day": np.tile(np.arange(days), n).astype(np.int16),
            "model": np.zeros(n * days, np.int32),
            "raw": np.zeros((n * days, 11), np.float32),
            "cap": np.ones(n * days, np.int32),
            "failure": np.zeros(n * days, np.int8),
            "days": days,
        }
        d["failure"][4] = 1
        d["failure"][days + 3] = 1
        # The three earlier origins per failure are retained; each event gets 16 votes.
        p, q, w, meta = paired_training(d, 2501)
        self.assertEqual(meta["unique_positive_events"], 2)
        self.assertEqual(meta["positive_origins"], 6)
        self.assertEqual(len(p), 96)
        self.assertEqual(p.shape, q.shape)
        self.assertAlmostEqual(float(w.sum()), 32, places=4)
        neg = np.flatnonzero((d["sn"] > 1) & (d["day"] == 2))
        for pool in hard_pools(d, neg):
            self.assertTrue(np.isin(pool, neg).all())
