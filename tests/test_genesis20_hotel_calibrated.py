import unittest

import numpy as np
from scripts.genesis20_hotel_calibrated import metrics, reference, sham


class CalibrationContract(unittest.TestCase):
    def test_future_reference_is_not_visible(self):
        baseline, later = object(), object()
        self.assertIs(reference([(9, baseline), (10, later)], 10), baseline)
        with self.assertRaises(ValueError):
            reference([(10, later)], 10)

    def test_uses_latest_strictly_prior_observed_reference(self):
        a, b, c = object(), object(), object()
        self.assertIs(reference([(1, a), (2, b), (9, c)], 8), b)

    def test_healthy_check_is_not_a_self_comparison(self):
        x = np.arange(13)[None, None, :]
        a, b = sham(x)
        np.testing.assert_equal(a[0, 0], np.arange(5))
        np.testing.assert_equal(b[0, 0], np.arange(7, 13))
        self.assertLess(a[0, 0, -1], b[0, 0, 0] - 2)

    def test_short_healthy_control_cannot_enter_qualification(self):
        with self.assertRaises(ValueError):
            sham(np.zeros((22, 20, 6)))

    def test_tied_rank_does_not_win(self):
        support = np.array([True, False, False, False])
        self.assertEqual(metrics(np.array([1, 1, 0, 0]), support), [0, 0])
        self.assertEqual(metrics(np.array([2, 1, 0, 0]), support), [1, 1])


class PrivateSplitContract(unittest.TestCase):
    def test_caller_manifest_only_and_no_ambiguous_pairs(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from scripts.genesis20_hotel_pressure_fit import private_layouts

        with TemporaryDirectory() as root:
            p = Path(root) / "split.json"
            names = ["toy" + str(n) for n in range(8)] + ["alpha+beta", "gamma"]
            p.write_text(json.dumps(names))
            groups, mapping = private_layouts(p)
            self.assertEqual(len(groups), 10)
            self.assertEqual(mapping["beta-alpha"], "alpha+beta")
            names[-1] = "alpha-beta"
            p.write_text(json.dumps(names))
            with self.assertRaises(ValueError):
                private_layouts(p)
