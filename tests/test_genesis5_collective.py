"""Mechanism controls only; passing a fixture is not a measured accuracy gain."""
import unittest

import numpy as np

from scripts import genesis5_collective as w


def capture(rows=3, typed=3, adverse=0, trace=True):
    row = [rows, adverse, rows if trace else 0, adverse if trace else 0,
           typed, typed if trace else 0]
    return np.tile(row, (180, 1)).astype(float)


def score(x):
    return w.score(x[:120], x[120:])


class TestCollective(unittest.TestCase):
    def test_algebra_is_a_negative_control(self):
        rng = np.random.default_rng(356)
        for i in range(100):
            x = capture()
            for n, e, k in ((0, 1, 4), (2, 3, 5)):
                x[:, n] = rng.poisson(20, 180)
                x[:, k] = rng.binomial(x[:, n].astype(int), .76)
                x[:, e] = rng.binomial(x[:, k].astype(int), .04)
            s = score(x)["scores"]
            with self.subTest(index=i):
                self.assertAlmostEqual(s["matched_single"], s["candidate"], delta=1e-15)

    def test_partial_labels_remain_unknown(self):
        x = capture(4, 0, 0)
        x[:120, 1] = np.nan
        x[120:, 4] = 1
        x[120:, 1] = 1
        out = score(x)
        self.assertEqual(out["support"]["journal"]["reference"]["rate_bounds"], (0., 1.))
        self.assertEqual(out["support"]["journal"]["current"]["rate_bounds"], (.25, 1.))
        self.assertEqual(out["scores"]["journal:adverse"], 0)
        self.assertIsNone(out["scores"]["trace:adverse"])

    def test_adverse_change_requires_distinct_support(self):
        x = capture(4, 4, 0)
        x[120:, 1] = 2
        s = score(x)["scores"]
        self.assertGreater(s["journal:adverse"], .95)
        self.assertEqual(s["journal:volume"], 0)
        self.assertEqual(s["without_family:journal"], 0)
        self.assertEqual(s["without_role:adverse"], 0)

    def test_identical_copies_do_not_strengthen_evidence(self):
        x = capture(4, 4, 0, trace=False)
        x[120:, 1] = 1
        baseline = score(x)["scores"]["candidate"]
        x[:, [2, 3, 5]] = x[:, [0, 1, 4]]
        self.assertEqual(score(x)["scores"]["candidate"], baseline)

    def test_no_evidence_abstains(self):
        out = score(np.zeros((180, 6)))
        self.assertEqual(set(out["scores"].values()), {None})
        self.assertIs(out["effect_authorized"], False)

    def test_proportional_volume_burst_is_not_an_adverse_rate_increase(self):
        x = capture(4, 4, 1)
        x[120:] *= 4
        out = score(x)["scores"]
        self.assertGreater(out["role:volume"], .95)
        self.assertEqual(out["role:adverse"], 0)

    def test_impossible_receipts_rejected(self):
        for col, val in [(0,-1), (1,4), (5,5), (1,np.nan), (0,np.inf), (0,1.5)]:
            x = capture()
            x[0, col] = val
            with self.subTest(col=col, val=val), self.assertRaises(ValueError):
                score(x)

    def test_native_no_forged_negative(self):
        for row, expected in (
            ([3,0,3,0,0,0], None), ([0,0,0,0,0,0], None),
            ([3,0,3,0,3,3], False), ([3,1,3,1,3,1], True),
        ):
            with self.subTest(row=row):
                actual = w.native(np.tile(row, (60,1)))
                self.assertEqual(actual, {"core12": expected, "extended19": expected})

    def test_absent_capture_is_not_a_volume_collapse(self):
        x = capture()
        x[120:,[0,1,4]] = np.nan
        out = score(x)
        self.assertEqual(out["unavailable_capture"], ["journal"])
        self.assertIsNone(out["scores"]["family:journal"])
        self.assertEqual(out["scores"]["candidate"], 0)
