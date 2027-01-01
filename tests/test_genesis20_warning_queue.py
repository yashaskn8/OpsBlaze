import unittest

import numpy as np

from scripts.genesis20_warning_queue import assess, queue


class WarningQueueChecks(unittest.TestCase):
    def test_expired_notification_is_reissued_not_retroactively_credited(self):
        ids = np.array([0] * 6)
        day = np.arange(6)
        val = np.ones(6)
        ties = ids
        at = queue(ids, day, ties, val, val, [1] * 6)
        self.assertEqual(at.tolist(), [0, 3])
        metrics, _ = assess(
            ids, at, np.array([0, 0, 0, 1, 1, 1]), np.array([0, 0, 0, 3, 2, 1]), [0]
        )
        self.assertEqual(
            (metrics["unique_hits"], metrics["known_false"], metrics["lead_days"]),
            (1, 1, [0, 0, 1]),
        )

    def test_reserve_positive_growth_only_then_backfill(self):
        ids = np.arange(6)
        day = np.zeros(6, int)
        risk = np.array([8.0, 7.0, 6.0, 5.0, 4.0, 3.0])
        change = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 20.0])
        self.assertEqual(
            queue(ids, day, ids, risk, change, [4], change_share=True).tolist(),
            [0, 1, 2, 5],
        )
        self.assertEqual(
            queue(ids, day, ids, risk, change * 0, [4], change_share=True).tolist(),
            [0, 1, 2, 3],
        )

    def test_prefix_invariance_and_tie_independence(self):
        r = np.random.default_rng(1331)
        epochs = np.tile(np.arange(51), 8)
        day = np.repeat(np.arange(8), 51)
        risk = r.integers(1, 4, len(day)).astype(float)
        change = r.integers(0, 3, len(day)).astype(float)
        tie = 1000 - epochs

        def go(e, d, t, s, c, b):
            a = queue(e, d, t, s, c, b, change_share=True)
            return list(zip(d[a].tolist(), e[a].tolist()))

        full = go(epochs, day, tie, risk, change, [8] * 8)
        cut = day < 4
        prefix = go(epochs[cut], day[cut], tie[cut], risk[cut], change[cut], [8] * 4)
        self.assertEqual(prefix, [row for row in full if row[0] < 4])
        ix = r.permutation(len(day))
        self.assertEqual(
            full, go(epochs[ix], day[ix], tie[ix], risk[ix], change[ix], [8] * 8)
        )
        self.assertEqual(len(full), 64)

    def test_censoring_issue_accounting_and_missing_opportunity(self):
        ids = np.array([1, 2, 3])
        issued = np.arange(3)
        y = np.array([1, 0, -1])
        lead = np.array([2, 0, 0])
        events = [1, 5]
        m, hits = assess(ids, issued, y, lead, events)
        self.assertEqual(
            (m["unique_hits"], m["known_false"], m["unresolved"], m["all_events"]),
            (1, 1, 1, 2),
        )
        self.assertEqual(hits.tolist(), [True, False])
        self.assertEqual(m["unconditional_recall"], 0.5)
        self.assertAlmostEqual(m["precision_lower"], 1 / 3)

    def test_invalid_inputs(self):
        a = np.arange(2)
        with self.assertRaises(ValueError):
            queue(a, a, a, a, a, [-1, 1])
        with self.assertRaises(ValueError):
            queue(a, a, a, np.array([1.0, np.nan]), a, [1, 1])
        with self.assertRaises(ValueError):
            queue(a * 0, a * 0, a, a, a, [2])

    def test_duplicate_before_cooldown_and_sparse_external_ids(self):
        a = np.array([1000000000000, 1000000000000, 1000000000000])
        t = np.array([0, 1, 1])
        v = np.ones(3)
        with self.assertRaises(ValueError):
            queue(a, t, a, v, v, [1, 1])
        with self.assertRaises(ValueError):
            queue(a, t, a, v, v, [0, 0])
        self.assertEqual(
            queue(a[:2], np.array([0, 3]), a[:2], v[:2], v[:2], [1, 0, 0, 1]).tolist(),
            [0, 1],
        )
