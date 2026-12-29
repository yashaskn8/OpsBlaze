"""Mechanistic controls, not accuracy evidence."""
import unittest

import numpy as np

from scripts.genesis5_anomaly import _flag, predict


class FrozenPhaseScan(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(83)
        self.normal = rng.normal(size=(840, 4))
        self.fit, self.cal, self.query = np.split(self.normal, [420, 630])

    def test_recurrent_phase_chosen_only_from_fit(self):
        n = len(self.normal)
        cycle = 10 * np.sin(2 * np.pi * np.arange(n) / 21)
        x = self.normal + cycle[:, None]
        s, f, p = predict(x[:420], x[420:630], x[630:], periods=(21, 42))
        self.assertEqual(p["period"], 21)
        altered = x[630:].copy()
        altered[33:] += 400
        ss, ff, pp = predict(x[:420], x[420:630], altered, periods=(21, 42))
        np.testing.assert_allclose(s[:33], ss[:33], rtol=1e-12, atol=1e-12)
        np.testing.assert_array_equal(f[:33], ff[:33])
        self.assertEqual(p, pp)

    def test_single_constant_break_is_not_absorbed_even_after_180_observations(self):
        self.normal[:, 1] = 5
        self.query[8:, 1] = -3
        score, flags, params = predict(self.fit, self.cal, self.query)
        self.assertGreater(score[-1], params["entry"])
        self.assertTrue(flags[-100:].all())
        self.assertTrue(flags[8:14].any())

    def test_all_constant_reference_has_no_phantom_alert_or_infinite_evidence(self):
        x = np.full((600, 3), 2.)
        query = x[:12].copy()
        query[4, 0] = 3
        s, flags, _ = predict(x[:300], x[300:500], query)
        self.assertTrue(np.isfinite(s).all())
        self.assertFalse(flags[:4].any())
        self.assertTrue(flags[4])
        s2, f2, _ = predict(x[:300], x[300:500], x[:64])
        self.assertFalse(f2.any())
        np.testing.assert_array_equal(s2, np.zeros(64))

    def test_fixed_direction_scan_separates_persistent_from_alternating(self):
        a = self.query.copy()
        b = self.query.copy()
        a[:, 0] = 8
        b[:, 0] = np.where(np.arange(len(b)) % 2, 8, -8)
        x = predict(self.fit, self.cal, a)[0]
        y = predict(self.fit, self.cal, b)[0]
        self.assertGreater(np.median(x[16:]), np.median(y[16:]))

    def test_ablation_same_timing_inference_permutation_preserves_scores(self):
        for ablate in (True, False):
            s, flags, p = predict(self.fit, self.cal, self.query, periods=(21,), phase_only=ablate)
            ss, ff, pp = predict(self.fit[:, ::-1], self.cal[:, ::-1], self.query[:, ::-1],
                                 periods=(21,), phase_only=ablate)
            np.testing.assert_allclose(s, ss, atol=1e-10)
            np.testing.assert_array_equal(flags, ff)
            self.assertEqual(p["period"], pp["period"])

    def test_known_cadence_required_and_no_missing_means_no_evidence(self):
        for period in ((True,), (0,), tuple(range(2, 12))):
            with self.assertRaises(ValueError):
                predict(self.fit, self.cal, self.query, periods=period)
        with self.assertRaises(ValueError):
            predict(self.fit, self.cal[:30], self.query)
        self.query[-1, 0] = np.nan
        with self.assertRaises(ValueError):
            predict(self.fit, self.cal, self.query)

    def test_entry_not_deduplicated_by_oracle_and_equal_boundary_releases(self):
        np.testing.assert_array_equal(_flag([1, 3, 2, 0, 2, 0, 0, 4], 2, 0),
                                      [False, True, True, True, True, True, False, True])
