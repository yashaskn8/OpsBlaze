"""Regression controls for independent offline research scoring."""

from unittest import TestCase

import numpy as np

from scripts.target_recovery_grade import (
    census,
    dispatch,
    historical,
    paired,
    recover,
    warnings,
)


class GradeTests(TestCase):
    def test_abstention_is_not_empty_prediction(self):
        measured = recover([(), (2,), (1, 2)], [None, (2,), (3, 2)])
        self.assertEqual(
            (measured["exact"], measured["decided"], measured["wrong"]), (1, 2, 1)
        )
        self.assertEqual((measured["tp"], measured["fp"], measured["fn"]), (2, 1, 1))
        self.assertAlmostEqual(measured["f1"], 2 / 3)
        self.assertIsNone(recover([()], [None])["precision"])

    def test_paired_counts_both_directions(self):
        result = paired([1, 0, 0, 1], [1, 1, 1, 0])
        self.assertEqual((result["gained"], result["lost"]), (2, 1))
        self.assertEqual(result["delta"], 0.25)
        self.assertLess(result["interval95"][0], 0)
        with self.assertRaises(ValueError):
            paired([True], [0, 1])
        self.assertEqual(paired([0] * 5, [1] * 5)["sign_p_two_sided"], 0.0625)
        self.assertEqual(paired([1], [1])["sign_p_two_sided"], 1)

    def test_historical_endpoints_and_archived_source(self):
        self.assertEqual(
            historical(),
            {
                "basis": [5, 27, 28],
                "effects": [24, 48],
                "temporal": [27, 36],
                "support": [38, 40],
                "vector": [19, 21],
                "july_richer": [43, 143],
                "may_original": [54, 170],
                "may_rejected": [48, 170],
            },
        )

    def test_invalid_warning_census_cannot_change_counts(self):
        ids = np.array([1, 1, 2])
        day = np.array([0, 1, 2])
        ledger = np.arange(3)
        targets = np.array([1, 2])
        slots = np.array([1, 1, 1])
        with self.assertRaises(ValueError):
            warnings(ids, day, ledger, np.zeros(3), np.zeros(3), targets, slots)
        with self.assertRaises(ValueError):
            warnings(
                ledger,
                day,
                ledger,
                np.array([0, 1, 2]),
                np.array([0, 2, 1]),
                targets,
                slots,
            )
        with self.assertRaises(ValueError):
            warnings(
                ledger, day, ledger, np.zeros(3), np.zeros(3), np.array([2, 2]), slots
            )
        with self.assertRaises(ValueError):
            dispatch(ledger, day, ledger, np.array([1.0, np.nan, 0.5]), slots)

    def test_census_model_boundary_gap_and_first_failure(self):
        d = {
            "day": np.array([4, 7, 9, 10, 11, 5, 6, 8, 9, 11]),
            "days": 14,
            "sn": np.array([0] * 5 + [1] * 5),
            "model": np.array([1, 1, 1, 2, 2] + [1] * 5),
        }
        pop = census(d, np.array([0, 1, 1, 0, 1, 0, 0, 0, 0, 0]))
        self.assertEqual(pop["targets"].tolist(), [0, 1])
        self.assertEqual(pop["rows"].tolist(), [0, 3, 5, 6, 7, 8])
        self.assertEqual(pop["outcome"].tolist(), [1, 1, -1, -1, -1, -1])
        self.assertEqual(pop["lead"].tolist(), [3, 1, 0, 0, 0, 0])
        d["day"][1] = 4
        with self.assertRaises(ValueError):
            census(d, np.zeros(10, dtype=np.int8))

    def test_budget_cooldown_ties_boundary_and_censor(self):
        ids = np.array([3, 2, 1, 2, 3, 2, 2])
        day = np.array([5, 5, 5, 6, 6, 7, 8])
        slots = np.array([0] * 5 + [1, 1, 0, 1])
        risk = np.array([0.9, 0.9, 0.2, 0.9, 0.1, 0.9, 0.9])
        issue = dispatch(ids, day, ids, risk, slots)
        self.assertEqual(issue.tolist(), [1, 4, 6])
        result, hit = warnings(
            ids,
            day,
            issue,
            np.array([1, 0, 1, 0, -1, 1, 1]),
            np.array([1, 0, 1, 0, 0, 1, 1]),
            np.array([2, 11]),
            slots,
        )
        self.assertEqual(hit.tolist(), [True, False])
        self.assertEqual((result["unresolved"], result["known_false"]), (1, 1))
        self.assertAlmostEqual(result["f1_lower"], 0.4)
        with self.assertRaises(ValueError):
            dispatch(ids, day, ids, risk, slots + 1)
        with self.assertRaises(ValueError):
            warnings(
                ids, day, issue[:-1], np.zeros(7), np.zeros(7), np.array([2]), slots
            )
