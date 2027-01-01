import unittest

import numpy as np
from scripts.genesis20_warning_guard import guarded_assess, guarded_dispatch
from scripts.genesis20_warning_queue import assess, queue


class WarningGuard(unittest.TestCase):
    def dispatch(self, ids, day, ties, risk, change, slots, **kw):
        out = guarded_dispatch(ids, day, ties, risk, change, slots, **kw)
        return out

    def test_sparse_clock_and_missing_risk_not_filled(self):
        ids = np.array([10**14, 27, 10**14, 27], np.uint64)
        day = np.array([0, 0, 3, 3], np.uint16)
        v = np.array([100, 80, 100, 80], np.uint64)
        avail = np.array([False, True, True, True])
        d = self.dispatch(ids, day, ids, v, v, [2, 0, 0, 2], risk_available=avail)
        self.assertEqual(d["issued"].tolist(), [1, 2, 3])
        self.assertEqual(d["unfilled_by_day"].tolist(), [1, 0, 0, 0])
        self.assertEqual(d["unavailable_risk_by_day"].tolist(), [1, 0, 0, 0])

    def test_unsigned_scores_and_tie_controls(self):
        ids = np.arange(3)
        scores = np.array([0, 1, 2], np.uint64)
        # Both raw and guarded dispatch must rank nine before zero.
        skew = np.array([0, 0, 9], np.uint64)
        self.assertEqual(queue(ids, [0] * 3, ids, skew, skew, [2]).tolist(), [2, 0])
        self.assertEqual(
            self.dispatch(ids, [0] * 3, ids, skew, skew, [2])["issued"].tolist(), [2, 0]
        )
        d = self.dispatch(ids, [0] * 3, ids, scores, scores, [3])
        self.assertEqual(d["issued"].tolist(), [2, 1, 0])
        with self.assertRaises(ValueError):
            self.dispatch(ids, [0] * 3, [0, 0, 1], scores, scores, [1])
        with self.assertRaises(ValueError):
            self.dispatch([0, 0], [0, 1], [0, 1], [1, 1], [1, 1], [1, 1])
        with self.assertRaises(ValueError):
            self.dispatch([0], [0], [0], np.array([2**53 + 1], np.uint64), [1], [1])

    def test_unknown_growth_only_never_claimed(self):
        ids = np.arange(8)
        day = np.zeros(8, int)
        risk = 10.0 - ids
        change = np.arange(8.0)
        a = self.dispatch(
            ids,
            day,
            ids,
            risk,
            change,
            [4],
            change_share=True,
            change_available=np.zeros(8, bool),
        )
        self.assertEqual(a["issued"].tolist(), [0, 1, 2, 3])
        b = self.dispatch(
            ids,
            day,
            ids,
            risk,
            np.full(8, np.nan),
            [4],
            change_share=True,
            change_available=np.zeros(8, bool),
        )
        self.assertEqual(a["issued"].tolist(), b["issued"].tolist())
        with self.assertRaises(ValueError):
            self.dispatch(ids, day, ids, risk, np.full(8, np.nan), [4])

    def test_clock_and_cap_malformed(self):
        for slots, h in (
            ([True], 3),
            ([1], True),
            ([1], 4),
            ([1.0], 3),
            ([1] * (367), 3),
            ([0], 0),
        ):
            with self.assertRaises(ValueError):
                self.dispatch([1], [0], [1], [2], [3], slots, horizon=h)
        with self.assertRaises(ValueError):
            self.dispatch([1, 1], [0, 0], [1, 1], [2, 2], [3, 3], [0])

    def test_proof_rejects_old_over_one_recall(self):
        ids = np.array([0, 1])
        issued = np.array([0, 1])
        y = np.array([1, 1])
        lead = np.array([1, 1])
        self.assertEqual(
            assess(ids, issued, y, lead, [0])[0]["unconditional_recall"], 2.0
        )
        with self.assertRaises(ValueError):
            guarded_assess(ids, [0, 0], issued, y, lead, [0], [2, 0, 0, 0])

    def test_proof_rejects_duplicate_claim_and_unsupported_input(self):
        ids = [1, 1, 2, 3]
        day = [0, 1, 1, 1]
        y = [1, 1, 0, -1]
        lead = [3, 2, 0, 0]
        args = (ids, day)
        budget = [1, 2, 0, 0]
        cases = (
            ([0, 0], y, lead, [1], budget),
            ([0, 1], y, lead, [1], budget),
            ([0, 2, 3], y, lead, [1, 1], budget),
            ([0, 2, 3], [1, 2, 0, 0], lead, [1], budget),
            ([0, 2, 3], y, [4, 2, 0, 0], [1], budget),
            ([0, 2, 3], y, [3, 1, 0, 0], [1], budget),
            ([0, 2, 3], y, [3, 2, 1, 0], [1], budget),
            ([0, 2, 3], y, lead, [1], [0, 2, 0, 0]),
            ([0, 2, 3], [1, -1, 0, -1], [3, 0, 0, 0], [1], budget),
            ([-1], y, lead, [1], budget),
        )
        for i, target, when, events, cap in cases:
            with self.assertRaises(ValueError):
                guarded_assess(*args, i, target, when, events, cap)
        result, hits = guarded_assess(*args, [3, 0, 2], y, lead, [1, 4], budget)
        self.assertEqual(
            (
                result["issued"],
                result["known_false"],
                result["unresolved"],
                result["unique_hits"],
            ),
            (3, 1, 1, 1),
        )
        self.assertEqual(hits.tolist(), [True, False])

    def test_complete_valid_random_equivalence_and_prefix(self):
        rng = np.random.default_rng(9142)
        for _ in range(30):
            ids = np.tile(np.arange(21), 9)
            day = np.repeat(np.arange(9), 21)
            risk = rng.integers(0, 10, len(ids))
            change = rng.integers(0, 3, len(ids))
            cap = rng.integers(1, 5, 9)
            a = self.dispatch(ids, day, ids, risk, change, cap, change_share=True)[
                "issued"
            ]
            b = queue(ids, day, ids, risk, change, cap, change_share=True)
            self.assertEqual(a.tolist(), b.tolist())
            ix = day < 5
            p = self.dispatch(
                ids[ix],
                day[ix],
                ids[ix],
                risk[ix],
                change[ix],
                cap[:5],
                change_share=True,
            )["issued"]
            self.assertEqual(p.tolist(), a[day[a] < 5].tolist())
