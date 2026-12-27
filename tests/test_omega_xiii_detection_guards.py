"""Defensive input, calibration, and outcome-provenance tests (offline)."""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend.evaluation.causal_streaming import CausalResidualDetector
from backend.evaluation.lifecycle_timing import LifecycleTimingModel
from backend.evaluation.log_evidence import LineEvidenceModel, observation
from backend.evaluation.multiscale_stream import (
    ewma,
    multiscale_features,
    prior_percentile,
)
from backend.evaluation.session_features import job_features
from backend.telemetry_intelligence import parse_raw_openstack_sessions
from backend.timeseries_intelligence import _streaming_series_scores
from scripts.run_omega_xiii_nab import counts, frontier, legacy


class _Scores:
    def predict_proba(self, data):
        return np.asarray([[0.5, 0.5]] * len(data))


class DetectionGuards(unittest.TestCase):
    def test_frozen_score_implementation_agrees_with_xii(self):
        values = np.random.default_rng(57).normal(12.0, 2.4, size=1000)
        np.testing.assert_allclose(
            legacy(values), _streaming_series_scores(list(values)), rtol=1e-12
        )

    def test_rank_curve_ties_move_together(self):
        th, tp, fp, tn, fn = frontier(
            np.asarray([1, 0, 1]), np.asarray([0.2, 0.2, 0.7])
        )
        self.assertEqual(len(th), 3)
        self.assertEqual(tp.tolist(), [0, 1, 2])
        self.assertEqual(fp.tolist(), [0, 0, 1])
        self.assertEqual((tp + fn).tolist(), [2, 2, 2])
        self.assertEqual((fp + tn).tolist(), [1, 1, 1])

    def test_causal_probability_rank_compares_only_previous_scores(self):
        x = np.r_[np.full(48, 0.5), 1.0, np.zeros(60), np.ones(80)]
        np.testing.assert_array_equal(prior_percentile(x[:48]), np.full(48, 0.5))
        scores = prior_percentile(x, 48)
        self.assertGreater(scores[48], 0.98)
        self.assertLess(scores[49], 0.02)
        self.assertEqual(scores[100], 0.5)
        np.testing.assert_array_equal(prior_percentile(x[:110], 48), scores[:110])
        for bad in (
            np.array([-0.1]),
            np.array([1.1]),
            np.array([np.nan]),
            np.array([True]),
            np.array(["0.1"]),
        ):
            with self.assertRaises(ValueError):
                prior_percentile(bad)

    def test_feature_prefix_invariance_across_season_boundaries(self):
        x = np.random.default_rng(22).normal(size=512)
        y = multiscale_features(x)
        self.assertEqual(y.shape, (512, 19))
        for n in [1, 23, 24, 25, 47, 48, 287, 288, 289, 450]:
            np.testing.assert_array_equal(y[:n], multiscale_features(x[:n]))
        for bad in (
            np.array([]),
            np.array(["1"]),
            np.array([True]),
            np.array([np.inf]),
            np.array([1e200]),
        ):
            with self.assertRaises(ValueError):
                multiscale_features(bad)
        for alpha in [0, 1.5, np.nan, True]:
            with self.assertRaises(ValueError):
                ewma(x, alpha)

    def test_metric_guard_does_not_treat_missing_as_normal(self):
        for labels, scores in (
            ([], []),
            ([0, 2], [0.1, 0.2]),
            ([1], [np.nan]),
            ([1], [0.1, 0.2]),
        ):
            with self.assertRaises(ValueError):
                frontier(np.asarray(labels), np.asarray(scores))
        with self.assertRaises(ValueError):
            counts(np.array([1, 0]), np.array([1.0, 0.0]))

    def test_failed_refit_cannot_destroy_prior_model(self):
        model = LineEvidenceModel()
        lines = ["kernel ready", "kernel ready", "device failure", "device failure"]
        model.fit(lines, [0, 0, 1, 1])
        before = model.score_window(lines)
        for invalid, labels in (
            (["a", "b"], [0, 1]),
            (lines, [0, 0, 1, True]),
            (["ok", "   "], [0, 1]),
        ):
            with self.assertRaises(ValueError):
                model.fit(invalid, labels)
        self.assertEqual(before, model.score_window(lines))
        with self.assertRaises(TypeError):
            model.score_window("single message")

    def test_no_cross_container_transitions(self):
        features = job_features([["1", "2"], ["3", "4"]])
        self.assertNotIn("edge:2:3", features)
        self.assertIn("edge:START:3", features)
        with self.assertRaises(ValueError):
            job_features([[]])
        with self.assertRaises(ValueError):
            job_features([["alert_label"]])

    def test_nonfinite_timing_and_incomplete_fit_dont_replace_known_model(self):
        model = LifecycleTimingModel()
        with self.assertRaises(ValueError):
            model.scores([(0.0, "a")])
        bases = [[(0.0, "a"), (1.0, "b"), (2.0, "c")]] * 10
        model.fit(bases)
        before = model.scores(bases[0])
        for bad in ([], [(float("nan"), "x")], [(2.0, "a"), (1.0, "b")], [(0.0, "")]):
            with self.assertRaises(ValueError):
                model.fit(bases + [bad])
        self.assertEqual(before, model.scores(bases[0]))
        self.assertGreater(
            model.scores([(0.0, "a"), (8.0, "b"), (19.0, "c")])[-1], before[-1]
        )

    def test_raw_types_and_limits_fail_before_inference(self):
        with self.assertRaises(ValueError):
            observation("INFO", "kernel", "A" * 4097)
        with self.assertRaises(ValueError):
            observation(None, "kernel", "x")
        with self.assertRaises(TypeError):
            CausalResidualDetector().observe(True)
        with self.assertRaises(TypeError):
            CausalResidualDetector().observe("7")
        model = LineEvidenceModel()
        model.classifier = _Scores()
        for records in ([], [""], ["a" * 4201], ["abc"] * 65537):
            with self.assertRaises(ValueError):
                model.score_window(records)


class OpenStackLabelBoundary(unittest.TestCase):
    def test_filename_cannot_supply_vm_ground_truth(self):
        named = "00000000-0000-4000-8000-000000000001"
        unrelated = "00000000-0000-4000-8000-000000000002"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "openstack_abnormal.log").write_text(
                f"[instance: {named}] booted\n[instance: {unrelated}] booted\n"
            )
            with self.assertRaisesRegex(ValueError, "manifest"):
                parse_raw_openstack_sessions(root)
            (root / "anomaly_labels.txt").write_text(named + "\n")
            normal, abnormal = parse_raw_openstack_sessions(root)
            self.assertEqual([r["instance_id"] for r in normal], [unrelated])
            self.assertEqual([r["instance_id"] for r in abnormal], [named])
            (root / "anomaly_labels.txt").write_text(
                "00000000-0000-4000-8000-000000000003"
            )
            with self.assertRaisesRegex(ValueError, "missing"):
                parse_raw_openstack_sessions(root)
            for invalid in [
                named + "\n" + named,
                named + "\npartly-corrupt",
                named + ":suffix",
            ]:
                (root / "anomaly_labels.txt").write_text(invalid)
                with self.assertRaisesRegex(ValueError, "manifest"):
                    parse_raw_openstack_sessions(root)
            (root / "abnormal_label.txt").write_text(named)
            with self.assertRaisesRegex(ValueError, "one explicit"):
                parse_raw_openstack_sessions(root)
