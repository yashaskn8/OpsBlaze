"""Unadjusted point, distinct page, source identity and strict calibration contracts."""
import unittest

import numpy as np

from backend.timeseries_intelligence import (
    _nab_alert_starts,
    _nab_grid_operating_point,
    _nab_labels,
    _robust_scale,
    _streaming_series_scores,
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

    def test_chunk_boundary_agrees_with_scalar_definition_and_prefixes(self):
        # Cross a real block boundary at both a short and a larger lookback.
        rng = np.random.default_rng(9)
        for win, n in ((7, 2067), (250, 800)):
            a = rng.normal(4.0, 3, n).cumsum()
            got = _streaming_series_scores(a, win=win)
            ref = np.zeros(n)
            ew = float(np.median(a[:win]))
            for i in range(win, n):
                med, scale = _robust_scale(a[i-win:i])
                ew = .2 * float(a[i]) + .8 * ew
                ref[i] = (.50 * (abs(a[i] - med) / scale)
                          + .30 * (abs(ew - med) / scale)
                          + .20 * (abs(a[i] - a[i-1]) / scale))
            np.testing.assert_allclose(got, ref, rtol=1e-13, atol=1e-13)
            np.testing.assert_allclose(got[:-3], _streaming_series_scores(a[:-3], win=win),
                                       rtol=1e-13, atol=1e-13)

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
        series = {"values": [1.] * 60, "anomaly_windows_idx": [(48, 53)]}
        v, h = series | {"series_id": "one"}, series | {"series_id": "two"}
        with self.assertRaisesRegex(ValueError, "identity"):
            run_nab_streaming_tsbad_evaluation([v], [v])
        r = run_nab_streaming_tsbad_evaluation([v], [h])
        self.assertIsNone(r["val_selected_threshold"])
        self.assertEqual(r["event_level_metrics"]["total_alert_starts"], 0)
        self.assertEqual(r["unadjusted_point_metrics"]["fn"], 6)

    def test_true_asset_time_is_distinguished_from_five_minute_estimate(self):
        base = {"values": [1.] * 60, "anomaly_windows_idx": [(48, 53)]}
        v, h = base | {"series_id": "one"}, base | {"series_id": "two"}
        stamped = h | {"timestamps_unix_seconds": np.arange(60) * 5.0}
        measured = run_nab_streaming_tsbad_evaluation([v], [stamped])
        self.assertEqual(measured["observed_asset_days"], 295/86400)
        self.assertIsNone(run_nab_streaming_tsbad_evaluation([v], [h])["observed_asset_days"])
        for axis in ([1], [float("nan")]*60, list(reversed(range(60)))):
            with self.assertRaises(ValueError):
                run_nab_streaming_tsbad_evaluation([v], [h | {"timestamps_unix_seconds": axis}])

    def test_average_precision_all_positive_is_one_and_empty_positive_set_is_undefined(self):
        base = {"values": [1.] * 60}
        v = base | {"series_id": "val", "anomaly_windows_idx": [(49, 50)]}
        pos = base | {"series_id": "pos", "anomaly_windows_idx": [(0, 59)]}
        neg = base | {"series_id": "neg", "anomaly_windows_idx": []}
        r = run_nab_streaming_tsbad_evaluation([v], [pos, neg])
        self.assertEqual([s["pr_auc"] for s in r["streams"]], [1.0, None])
        self.assertEqual(r["pr_auc_eligible_streams"], 1)
        self.assertEqual(r["mean_pr_auc"], 1.0)
        self.assertIsNone(run_nab_streaming_tsbad_evaluation([v], [neg])["mean_pr_auc"])
