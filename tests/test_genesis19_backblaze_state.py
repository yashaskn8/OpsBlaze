"""Temporal contract checks, not authentic forecasting qualification."""

import unittest

import numpy as np

from scripts.genesis19_backblaze_state import state_features


def fixture():
    raw = np.ones((12, 11), dtype=np.float32)
    raw[:, 0] = np.arange(12)
    return dict(sn=np.zeros(12), model=np.zeros(12), day=np.arange(12), raw=raw)


class TestPredictableState(unittest.TestCase):
    def test_prefix_invariance_and_raw_output(self):
        d = fixture()
        rows = np.array([0, 1, 5])
        x = state_features(d, rows)
        self.assertTrue(np.array_equal(x[0], np.zeros(29)))
        self.assertEqual(x[1, 0], 1)
        self.assertEqual(x[1, 9], 1)
        d["raw"][6:] = 900
        d["failure"] = np.ones(12)
        self.assertTrue(np.array_equal(x, state_features(d, rows)))

    def test_gaps_and_entity_changes_cut_history(self):
        for field in ("sn", "model", "day"):
            d = fixture()
            d[field][5:] += 3
            x = state_features(d, np.array([5, 6]))
            self.assertTrue(np.array_equal(x[0], np.zeros(29)), field)
            self.assertEqual(x[1, 9], 1)

    def test_missing_reset_and_temperature_are_distinct(self):
        d = fixture()
        d["raw"][6, 0] = -1
        x = state_features(d, np.array([7, 8]))
        self.assertEqual(x[0, 9], 0)
        self.assertEqual(x[1, 9], 1)
        d = fixture()
        d["raw"][6, 0] = 0
        x = state_features(d, np.array([6, 7]))
        self.assertEqual(x[0, 18], 1)
        self.assertEqual(x[0, 9], 0)
        self.assertEqual(x[1, 9], 1)
        self.assertGreater(x[0, -1], 1)

    def test_invalid_row_cannot_access_future(self):
        with self.assertRaises(ValueError):
            state_features(fixture(), np.array([-1]))
