import itertools
import unittest

import numpy as np
from scripts.genesis20_hotel_missing import certify, rank_bounds, score_bounds
from scripts.genesis20_hotel_pressure import features, ranks, score, select


class CompleteObservationEnvelopes(unittest.TestCase):
    def test_every_small_rank_completion(self):
        a = np.array([0.0, np.nan, 1.0, np.nan, 2.0])[:, None]
        lo, hi = rank_bounds(a)
        for u, v in itertools.product([-2.0, 0.0, 0.5, 1.0, 1.5, 2.0, 4.0], repeat=2):
            x = a.copy()
            x[1] = u
            x[3] = v
            r = ranks(x)
            self.assertTrue(np.all(lo <= r) and np.all(r <= hi))

    def test_completed_finite_profiles_original_prediction_and_ties(self):
        rng = np.random.default_rng(522)
        for _ in range(20):
            x = np.exp(rng.normal(size=(9, 20, 11)))
            y = x * np.exp(rng.normal(size=x.shape))
            w = rng.normal(size=60)
            m, v, _ = features(x, y)
            s = score(m, v, w)
            lo, hi = score_bounds(x, y, w)
            t = 0.3
            self.assertTrue(np.all(lo <= s) and np.all(s <= hi))
            result = certify(x, y, w, t)
            self.assertEqual(result["selected"], tuple(np.flatnonzero(select(s, t))))
            self.assertEqual(result["top1"], int(np.argmax(s)))
        x = np.ones((9, 20, 11))
        self.assertIsNone(certify(x, x, np.ones(60), 0.5)["top1"])

    def test_many_adversarial_full_sample_completions(self):
        rng = np.random.default_rng(4782)
        for trial in range(35):
            n = int(rng.integers(4, 18))
            ref = np.exp(rng.normal(size=(n, 20, 7)))
            cur = ref * np.exp(rng.normal(size=ref.shape))
            mask = rng.random(ref.shape) < 0.03
            cut = rng.random(cur.shape) < 0.12
            missing_ref = np.where(mask, np.nan, ref)
            missing_cur = np.where(cut, np.nan, cur)
            w = rng.normal(size=60)
            t = float(rng.uniform(-2, 2))
            result = certify(missing_ref, missing_cur, w, t)
            lo, hi = result["lower"], result["upper"]
            for _ in range(5):
                a = np.where(mask, np.exp(rng.uniform(-12, 25, size=ref.shape)), ref)
                b = np.where(cut, np.exp(rng.uniform(-12, 25, size=cur.shape)), cur)
                m, v, _ = features(a, b)
                s = score(m, v, w)
                self.assertTrue(np.all(lo <= s) and np.all(s <= hi), trial)
                if result["top1"] is not None:
                    self.assertEqual(result["top1"], int(np.argmax(s)))
                if result["selected"] is not None:
                    self.assertEqual(
                        result["selected"], tuple(np.flatnonzero(select(s, t)))
                    )

    def test_reference_floor_cross_peer_dependency(self):
        ref = np.ones((6, 20, 5))
        current = ref.copy()
        # One missing calibration sample makes that column's effective floor
        # unknown for every row, not just for the absent service.
        ref[3, 4, 0] = np.nan
        w = np.zeros(60)
        w[4] = 1
        lo, hi = score_bounds(ref, current, w)
        np.testing.assert_allclose(lo, -1, atol=1e-10)
        np.testing.assert_allclose(hi, 1, atol=1e-10)

    def test_missing_instruction_invalidates_derived_work(self):
        ref = np.ones((6, 20, 5))
        c = ref.copy()
        c[0, 17, :] = np.nan
        w = np.zeros(60)
        w[19] = 1
        lo, hi = score_bounds(ref, c, w)
        self.assertLess(lo[0], -0.99)
        self.assertGreater(hi[0], 0.99)
        self.assertGreater(hi[1] - lo[1], 0.39)

    def test_no_observability_is_not_null_evidence(self):
        a = np.full((10, 20, 7), np.nan)
        q = certify(a, a, np.ones(60), 1)
        self.assertIsNone(q["top1"])
        self.assertIsNone(q["selected"])

    def test_strict_finite_domain_validation(self):
        a = np.ones((6, 20, 4))
        with self.assertRaises(ValueError):
            certify(a * 1e101, a, np.ones(60), 1)
        with self.assertRaises(ValueError):
            certify(a, a, np.ones(60), np.nan)
