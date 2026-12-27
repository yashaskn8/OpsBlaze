"""Unadjusted point, distinct page, source identity and strict calibration contracts."""
import unittest
import numpy as np

from backend.timeseries_intelligence import (
    _nab_alert_starts, _nab_grid_operating_point, _nab_labels, _streaming_series_scores,
    run_nab_streaming_tsbad_evaluation,
)


class TestNabEvaluationIntegrity(unittest.TestCase):
    def test_scores_do_not_appear_after_four_future_samples_arrive(self):
        data = [1 + i % 3 for i in range(75)]
        data[48:53] = [20] * 5
        full = _streaming_series_scores(data)
        self.assertGreater(full[48], 0)
        for end in range(47, 55):
            np.testing.assert_array_equal(_streaming_series_scores(data[:end]), full[:end])

    def test_fpr_budget_counts_and_infeasible_grid(self):
        y = np.array([False] * 100 + [True] * 3)
        score = np.array([10.] * 6 + [0.] * 94 + [10.] * 3)
        self.assertIsNone(_nab_grid_operating_point(y, score))
        score[0] = 0.
        self.assertEqual(_nab_grid_operating_point(y, score), 8.)
        with self.assertRaises(ValueError):
            _nab_grid_operating_point(~np.ones(2, dtype=bool), np.ones(2))

    def test_one_page_cannot_claim_two_events_and_repeat_pages_cost_precision(self):
        y = _nab_labels(14, [(2, 5), (4, 5), (8, 12)])
        p = np.zeros(len(y), dtype=bool)
        p[1:10] = True       # Began outside, touches both truth episodes.
        p[[10, 12]] = True   # One new start at 12, not 10 (continues from 9).
        ev = _nab_alert_starts(y, p)
        self.assertEqual((ev["overlap"], ev["episodes"], ev["outside"]), (2, 2, 1))
        self.assertEqual(ev["latencies"], [4])
        p = np.array([False, False, True, False, True, False, True] + [False] * 7)
        ev = _nab_alert_starts(y, p)
        self.assertEqual((ev["alerts"], ev["duplicate"], ev["outside"]), (3, 1, 1))

    def test_invalid_windows_and_scores_fail_closed(self):
        for intervals in [[(-3, 1)], [(1, 10)], [(4, 2)], [(True, 2)], [(.5, 3)]]:
            with self.assertRaises(ValueError):
                _nab_labels(10, intervals)
        for values in ([1., np.nan], ["3"], [True], [], [1e101]):
            with self.assertRaises(ValueError):
                _streaming_series_scores(values)

    def test_public_entrypoint_reports_calibration_abstention_and_overlap_rejection(self):
        series = dict(values=[1.] * 60, anomaly_windows_idx=[(48, 53)])
        v, h = series | {"series_id": "one"}, series | {"series_id": "two"}
        with self.assertRaisesRegex(ValueError, "identity"):
            run_nab_streaming_tsbad_evaluation([v], [v])
        r = run_nab_streaming_tsbad_evaluation([v], [h])
        self.assertIsNone(r["val_selected_threshold"])
        self.assertEqual(r["event_level_metrics"]["total_alert_starts"], 0)
        self.assertEqual(r["unadjusted_point_metrics"]["fn"], 6)
