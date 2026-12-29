"""Opt-in dimensional floors, not a new accuracy estimator or verified source."""

import math
import random
import unittest

from backend import security_forecasting as legacy_fc
from backend.evaluation import genesis5_reference_units as fc


class TestDeclaredForecastReference(unittest.TestCase):
    def setUp(self):
        rng = random.Random(41735)
        self.values = [2 + .4 * math.sin(i * math.tau / 24) + rng.uniform(-.02, .02)
                       for i in range(500)]

    def test_retains_legacy_conservative_tiny_signal_behavior(self):
        # Existing tests require nonzero error for small alternating signals;
        # opt-in reference must not silently replace that existing contract.
        scaled = [v * 1e-6 for v in self.values]
        legacy = legacy_fc.forecast_series(scaled)
        self.assertIsNone(legacy["detected_seasonal_period"])
        self.assertNotIn("reference_scale", legacy)
        self.assertEqual(legacy["selected_method"], "persistence")
        corrected = fc.forecast_series_with_reference(scaled, reference_scale=1e-6)
        self.assertEqual(corrected["detected_seasonal_period"], 24)
        self.assertEqual(corrected["selected_method"], "seasonal_trend")
        for unit in (1e-11, 1e-200, 1e-300):
            row = legacy_fc.forecast_series([unit * (-1)**i for i in range(120)],
                                     horizons=(1,), lower_bound=None)["horizons"]["300s"]
            self.assertTrue(row["backtest_rmse"] >= row["backtest_mae"] > 0)

    def test_all_dimensional_metrics_remain_in_physical_units(self):
        normal = legacy_fc.forecast_series(self.values, step_seconds=3600)
        for scale in (1., 1e-6, 1e-150, 1e-300, 1e95):
            kwargs = dict(reference_scale=scale, step_seconds=3600)
            with self.subTest(reference=scale):
                current = fc.forecast_series_with_reference([scale * v for v in self.values], **kwargs)
                self.assertEqual(current["reference_scale"], scale)
                self.assertEqual(current["detected_seasonal_period"], normal["detected_seasonal_period"])
                self.assertEqual(current["selected_method"], normal["selected_method"])
                for key, row in normal["horizons"].items():
                    other = current["horizons"][key]
                    for field in ("estimate", "lower_90", "upper_90", "interval_width_90",
                                  "mean_backtest_width_90", "persistence_mean_width_90",
                                  "winkler_score_90", "persistence_winkler_score_90",
                                  "backtest_mae", "backtest_rmse", "persistence_mae"):
                        self.assertAlmostEqual(other[field] / scale, row[field], delta=5e-12)
                    self.assertEqual(other["empirical_coverage_90"], row["empirical_coverage_90"])
                    self.assertEqual(other["concept_drift"], row["concept_drift"])
                    self.assertEqual(other["interval_width_90"], other["upper_90"] - other["lower_90"])

    def test_drift_and_jump_reference_dimensions(self):
        for reference in (1., 1e-12, 1e-300, 1e95):
            repeated = [reference] * 24 + [8 * reference] * 24
            self.assertTrue(fc._detect_concept_drift(repeated, reference_scale=reference))
            state = fc._Calibration(reference_scale=reference)
            # A last jump large enough for expansion, but not for the
            # tail-average fallback (which would already select max).
            for residual in [reference] * 43 + [2 * reference]:
                state.admit(residual, None)
            self.assertAlmostEqual(state.radius() / reference, 2.4, delta=1e-12)
        self.assertFalse(fc._detect_concept_drift([.001] * 24 + [.008] * 24))

    def test_preserves_bounds_horizons_missing_and_default_rollback(self):
        values = [None if i % 11 == 0 else (v - 2) * 1e-12 for i, v in enumerate(self.values)]
        baseline = legacy_fc.forecast_series(values, lower_bound=None)
        copy = values.copy()
        current = fc.forecast_series_with_reference(
            values, reference_scale=1e-12, lower_bound=-.3e-12, upper_bound=.3e-12,
            step_seconds=3600, horizons=(6, 24),
        )
        self.assertEqual(values, copy)
        self.assertEqual(current["observed_points"], sum(v is not None for v in values))
        self.assertIsNone(current["horizons"].get("300s"))
        self.assertEqual(set(current["horizons"]), {"21600s", "86400s"})
        for row in current["horizons"].values():
            self.assertTrue(-.3e-12 <= row["lower_90"] <= row["estimate"] <= row["upper_90"] <= .3e-12)
        self.assertEqual(legacy_fc.forecast_series(values, lower_bound=None), baseline)
        few = fc.forecast_series_with_reference([None] * 499 + [0.], reference_scale=1.)
        self.assertEqual(few["state"], "insufficient_data")
        self.assertFalse(few["horizons"])

    def test_reference_range_and_inputs_are_fail_closed(self):
        for invalid in (None, True, "1", 0, -1, float("nan"), float("inf"), 1e-301,
                        1e101, 10**500):
            with self.subTest(reference=invalid), self.assertRaises(ValueError):
                fc.forecast_series_with_reference(self.values, reference_scale=invalid)
        for bad, ref in (([0.] * 501, 1.), ([True] * 500, 1.), ([1.] * 500, 1e-300),
                         ([1e-300] * 500, 1e100), ([1e101] * 500, 1e100)):
            with self.assertRaises(ValueError):
                fc.forecast_series_with_reference(bad, reference_scale=ref)
        with self.assertRaises(ValueError):
            fc.forecast_series_with_reference([1e-300] * 500, reference_scale=1e-300,
                                              upper_bound=10.)
        with self.assertRaises(ValueError):
            fc.forecast_series_with_reference(self.values, reference_scale=1., horizons=tuple(range(1, 8)))
