import unittest

import numpy as np

from backend.evaluation.context_log_guard import (
    Certificate,
    fit_context_certificates,
    guarded_decision,
    lower_wilson,
)


class TestHistoricalContextBounds(unittest.TestCase):
    def test_wilson_bounds_monotonicity_and_reject_invalid_counts(self):
        for n in (1, 2, 15, 100):
            a = [lower_wilson(k, n) for k in range(n + 1)]
            self.assertEqual(a, sorted(a))
            self.assertTrue(all(0 <= x <= 1 for x in a))
        for k, n in ((1, 0), (-1, 3), (0, 2**55), (True, 3), (2.0, 3)):
            with self.assertRaises(ValueError):
                lower_wilson(k, n)

    def test_generator_matches_reference_and_unknowns_are_not_normal_certificates(self):
        table = {"good": Certificate(.01, .98, 3), "bad": Certificate(.99, .01, 2),
                 "young": Certificate(1., 0., 1)}
        rng = np.random.default_rng(14)
        for _ in range(120):
            tokens = rng.choice(["good", "bad", "young", "unknown"], rng.integers(0, 50)).tolist()
            base = bool(rng.integers(2))
            expected = "bad" in tokens or (base and (not tokens or any(t != "good" for t in tokens)))
            self.assertEqual(guarded_decision(np.bool_(base), iter(tokens), table, days=2,
                                              margin=.95, allow_clear=True), expected)

    def test_malformed_configuration_or_late_evidence_cannot_silently_clear(self):
        t = {"x": Certificate(1., 0., 2)}
        for base, days, margin, clear in (("false", 2, .5, True), (True, 0, .5, True),
                                          (True, 2, float("nan"), True), (True, 2, .5, "false")):
            with self.assertRaises(ValueError):
                guarded_decision(base, ["x"], t, days=days, margin=margin, allow_clear=clear)
        with self.assertRaises(ValueError):
            guarded_decision(True, ["x", None], t, days=1, margin=.8, allow_clear=False)
        with self.assertRaises(ValueError):
            Certificate(float("nan"), .5, 2)
        with self.assertRaises(ValueError):
            fit_context_certificates([["k", 1., 3]], [])
        with self.assertRaises(ValueError):
            fit_context_certificates([["k", 1, 3]], [{"id": True, "templates": []}])

    def test_inference_bound_stops_an_unbounded_generator(self):
        from itertools import repeat
        with self.assertRaisesRegex(ValueError, "too many"):
            guarded_decision(False, repeat("k"), {}, days=1, margin=.9, allow_clear=False)

    def test_boolean_publisher_labels_are_preserved_without_accepting_float_labels(self):
        windows = [{"id": 16, "templates": [("t", 3)]}]
        integer = fit_context_certificates([("t", 1, 3)], windows)
        self.assertEqual(fit_context_certificates([("t", True, 3)], windows), integer)
        self.assertEqual(fit_context_certificates([("t", np.bool_(True), 3)], windows), integer)
