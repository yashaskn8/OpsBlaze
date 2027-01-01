import unittest

import numpy as np

from scripts.genesis18_backblaze_fit import features
from scripts.genesis20_warning_queue import queue
from scripts.genesis22_forecast_continuous import cold_view, receipt, score


def example():
    ids = np.repeat(np.arange(5), 8).astype(np.int32)
    day = np.tile(np.arange(8), 5).astype(np.int16)
    raw = np.zeros((len(day), 11), np.float32)
    raw[:, 1] = 10_000
    raw[(ids == 0) & (day >= 3), 0] = 20
    raw[(ids == 1) & (day >= 3), 0] = 15
    raw[(ids == 2) & (day >= 5), 0] = 20
    raw[(ids == 3), 3] = -1
    return {
        "sn": ids,
        "day": day,
        "model": np.where((ids == 1) & (day >= 3), 1, 0).astype(np.int32),
        "raw": raw,
        "cap": np.ones(len(day), np.int32),
        "failure": np.zeros(len(day), np.int8),
        "models": ["A", "B"],
        "serials": [str(i) for i in range(5)],
        "days": 8,
    }


class Probe:
    def predict_proba(self, x):
        p = np.clip(0.01 + 0.05 * x[:, 46], 0.001, 0.9)
        return np.column_stack((1 - p, p))


class ContinuousHistoryTests(unittest.TestCase):
    def test_exact_boundary_feature_equivalence_with_real_slice(self):
        d = example()
        # Deliberately remove observations in one device's history.
        keep = ~((d["sn"] == 2) & (d["day"] == 2))
        for k in ("sn", "day", "model", "raw", "cap", "failure"):
            d[k] = d[k][keep]
        ix = np.flatnonzero(d["day"] >= 3)
        sliced = d.copy()
        for k in ("sn", "day", "model", "raw", "cap", "failure"):
            sliced[k] = d[k][ix]
        self.assertTrue(
            np.array_equal(
                features(cold_view(d, 3), ix), features(sliced, np.arange(len(ix)))
            )
        )
        # A real model change must already reset history in both arms.
        row = np.flatnonzero((d["sn"] == 1) & (d["day"] == 3))
        self.assertTrue(
            np.array_equal(features(d, row), features(cold_view(d, 3), row))
        )

    def test_preboundary_and_future_perturbation(self):
        d = example()
        ix = np.arange(len(d["day"]))
        wr, wg, cr, cg = score(d, ix, Probe(), 3)
        prefix = d["day"] < 3
        self.assertTrue(np.array_equal(wr[prefix], cr[prefix]))
        self.assertTrue(np.array_equal(wg[prefix], cg[prefix]))
        change = (d["sn"] == 0) & (d["day"] == 3)
        self.assertGreater(float(wg[change][0]), float(cg[change][0]))
        self.assertGreater(float(wr[change][0]), float(cr[change][0]))
        d["raw"][d["day"] >= 5] = 99999
        second = score(d, ix, Probe(), 3)
        for a, b in zip((wr, wg, cr, cg), second, strict=True):
            self.assertTrue(np.array_equal(a[d["day"] < 5], b[d["day"] < 5]))

    def test_real_preboundary_cooldown_preserved(self):
        # An alert on calendar day 2 remains active at boundary day 3.
        ids = np.tile(np.arange(3), 6)
        day = np.repeat(np.arange(6), 3)
        risk = np.tile([10, 9, 8], 6)
        g = np.zeros(len(day))
        for candidate in (risk, risk + np.where(day >= 3, 0, 0)):
            issued = queue(ids, day, ids, candidate, g, [0, 0, 1, 1, 1, 1])
            self.assertEqual(
                list(zip(day[issued].tolist(), ids[issued].tolist())),
                [(2, 0), (3, 1), (4, 2), (5, 0)],
            )

    def test_prior_and_target_warning_charges(self):
        ids = np.array([1, 2, 3, 4])
        day = np.array([0, 1, 2, 3])
        issued = np.arange(4)
        y = np.array([1, 1, -1, 0])
        lead = np.array([1, 2, 0, 0])
        r, hits = receipt(ids, day, issued, y, lead, [2, 5], [1, 2, 5], [1, 1, 1, 1], 3)
        self.assertEqual(
            (
                r["issued"],
                r["preboundary_issues"],
                r["known_false"],
                r["unresolved"],
                r["prior_window_positive_notifications"],
                r["target_hits"],
                r["target_hits_from_preboundary_issue"],
            ),
            (4, 3, 1, 1, 1, 1, 1),
        )
        self.assertEqual(r["unconditional_recall"], 0.5)
        self.assertEqual(r["target_precision_lower"], 0.25)
        self.assertEqual(hits.tolist(), [True, False])
        with self.assertRaises(ValueError):
            receipt(ids, day, issued, y, lead, [2, 5], [2, 5], [1, 1, 1, 1], 3)
        with self.assertRaises(ValueError):
            receipt(ids, day, issued, y, lead, [2, 5], [1, 2, 5], [0, 1, 1, 1], 3)
