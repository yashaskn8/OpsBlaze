"""Regression contracts for strictly prefix-invariant streamed observations."""

import math
import unittest

from backend.evaluation.causal_streaming import CausalResidualDetector


class TestCausalScores(unittest.TestCase):
    def test_prefix_invariance_including_warmup(self):
        x = [math.sin(i / 3) for i in range(40)] + [7.0, 7.0, -3.0]

        def run(xs):
            d = CausalResidualDetector(season_steps=7, warmup=8)
            return [d.observe(v) for v in xs]

        full = run(x)
        for n in range(len(x) + 1):
            self.assertEqual(run(x[:n]), full[:n])

    def test_sustained_change_and_bounded_state(self):
        d = CausalResidualDetector(season_steps=5, warmup=8)
        self.assertEqual([d.observe(10) for _ in range(40)], [(0.0, 0.0)] * 40)
        peak = d.observe(20)
        self.assertGreater(peak[0], 5.0)
        self.assertGreater(d.observe(10)[1], 2.0)
        self.assertEqual(len(d.history), 5)

    def test_nonfinite_rejection_is_atomic(self):
        a, b = CausalResidualDetector(), CausalResidualDetector()
        for d in (a, b):
            for n in range(60):
                d.observe(n)
        for bad in [float("inf"), float("nan"), 1e101]:
            with self.assertRaises(ValueError):
                a.observe(bad)
        self.assertEqual(a.observe(20), b.observe(20))
        self.assertEqual(a.count, b.count)

    def test_arguments_bounded(self):
        for kwargs in ({"season_steps": 1}, {"season_steps": 4097}, {"warmup": 0}):
            with self.assertRaises(ValueError):
                CausalResidualDetector(**kwargs)
