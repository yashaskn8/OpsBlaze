"""Temporal policy, cross-container identity, and reference-memory contracts."""

from __future__ import annotations

import gzip
import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend.evaluation.calibration_boundary import above_normal_max
from backend.evaluation.container_reference import ContainerReference
from backend.evaluation.lifecycle_profile import LifecycleReferences, signature
from backend.evaluation.signal_regimes import (
    hysteresis,
    joint_alert_state,
    regime_features,
)
from backend.telemetry_intelligence import parse_raw_openstack_sessions
from scripts.omega_xiii_paired_intervals import paired_intervals
from scripts.run_omega_xiii_external_smd import cutoff_score, vote
from scripts.validate_omega_xiii_detection_receipts import inspect_frontier


class RegimeContracts(unittest.TestCase):
    def test_calibration_boundary_does_not_consume_positive_values(self):
        normal = np.array([0.12, 0.3, 0.55, 0.55])
        boundary = above_normal_max(normal)
        self.assertFalse(np.any(normal >= boundary))
        self.assertEqual(boundary, np.nextafter(0.55, np.inf))
        for invalid in ([], [np.nan], np.ones((2, 2)), np.array([".4"])):
            with self.assertRaises(ValueError):
                above_normal_max(np.asarray(invalid))

    def test_invalid_archive_cannot_reach_outside_directory(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "anomaly_labels.txt").write_text(
                "00000000-0000-4000-8000-000000000001"
            )
            duplicate = root / "duplicate.log"
            try:
                duplicate.symlink_to(root / "anomaly_labels.txt")
            except OSError as exc:
                if getattr(exc, "winerror", None) != 1314:
                    raise
                # Exercise a real second directory entry when Windows denies symlinks.
                duplicate.hardlink_to(root / "anomaly_labels.txt")
                self.assertGreater(duplicate.stat().st_nlink, 1)
            with self.assertRaisesRegex(ValueError, "links"):
                parse_raw_openstack_sessions(root)
            (root / "duplicate.log").unlink()
            for i in range(65):
                (root / f"{i}.log").write_text("")
            with self.assertRaisesRegex(ValueError, "budget"):
                parse_raw_openstack_sessions(root)

    def test_policy_rejects_coercions_and_broken_probability_vectors(self):
        for values in (
            np.array([True]),
            np.array(["0.8"]),
            np.array([1.1]),
            np.array([np.nan]),
        ):
            with self.assertRaises(ValueError):
                joint_alert_state(values, 0.7, 0.95, 1, 1)
            with self.assertRaises(ValueError):
                hysteresis(values, 0.7, 0.1, 1)
        with self.assertRaises(ValueError):
            joint_alert_state(np.ones(1), 0.7, 0.95, True, 1)

    def test_external_vote_and_continuous_score_share_one_unit(self):
        cols = [np.asarray([0.1, 0.8]), np.asarray([0.8, 0.9]), np.asarray([0.8, 0.2])]
        for needed in (1, 2, 3):
            pred = vote(np.column_stack(cols) >= 0.5, needed)
            np.testing.assert_array_equal(pred, cutoff_score(cols, needed) >= 0.5)
        with self.assertRaises(ValueError):
            vote(np.column_stack(cols), 2)

    def test_lossless_frontier_rejects_invented_precision(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "frontier.gz"
            header = "threshold,tp,fp,tn,fn,precision,recall\n"
            rows = "2,0,0,1,1,0,0\n1,1,0,1,0,1,1\n0,1,1,0,0,.5,1\n"
            with gzip.open(file, "wt") as f:
                f.write(header + rows)
            self.assertEqual(inspect_frontier(file, 1, 1), 3)
            with gzip.open(file, "wt") as f:
                f.write(header + rows.replace(".5,1", "1,1"))
            with self.assertRaisesRegex(ValueError, "metric"):
                inspect_frontier(file, 1, 1)

    def test_no_alert_is_backdated(self):
        s = np.array([0.1, 0.8, 0.81, 0.1, 0.1, 0.1, 0.99, 0.1, 0.12])
        np.testing.assert_array_equal(
            hysteresis(s, 0.75, 0.1, 2), [0, 0, 1, 1, 0, 0, 0, 0, 0]
        )
        np.testing.assert_array_equal(
            joint_alert_state(s, 0.75, 0.95, 2, 1), [0, 0, 1, 1, 0, 0, 1, 1, 0]
        )
        for j in range(1, len(s) + 1):
            np.testing.assert_array_equal(
                joint_alert_state(s[:j], 0.75, 0.95, 2, 1),
                joint_alert_state(s, 0.75, 0.95, 2, 1)[:j],
            )
            np.testing.assert_array_equal(
                hysteresis(s[:j], 0.75, 0.1, 2), hysteresis(s, 0.75, 0.1, 2)[:j]
            )

    def test_cadence_features_have_no_future_signal(self):
        x = np.arange(181, dtype=float) % 7
        t = np.r_[np.arange(120) * 1800.0, (np.arange(61) + 120) * 3600.0]
        matrix = regime_features(x, t)
        for n in [1, 24, 48, 120, 121, 180]:
            np.testing.assert_array_equal(regime_features(x[:n], t[:n]), matrix[:n])
        with self.assertRaises(ValueError):
            regime_features(x, t[::-1])

    def test_reference_training_job_can_be_excluded(self):
        jobs = {"a": [["1", "1", "2"]], "b": [["3", "3", "4"]], "c": [["9", "9", "0"]]}
        ref = ContainerReference()
        ref.fit(jobs, {"a": 0, "b": 0, "c": 1})
        included = ref.features(jobs["a"])
        excluded = ref.features(jobs["a"], exclude="a")
        self.assertLess(included[0], 1e-12)
        self.assertGreater(excluded[0], 0.9)
        with self.assertRaises(ValueError):
            ref.fit(jobs, {"a": 1, "b": 1, "c": 1})
        np.testing.assert_array_equal(included, ref.features(jobs["a"]))

    def test_vm_reference_ignores_absolute_clock_and_validates_fit_transaction(self):
        seq = [(0.0, "start"), (1.0, "sync"), (2.0, "end")]
        ref = LifecycleReferences()
        ref.fit([seq for _ in range(5)])
        shifted = [(t + 1_000_000, key) for t, key in seq]
        self.assertEqual(signature(seq), signature(shifted))
        expected = ref.scores([seq])
        self.assertTrue(np.allclose(expected, 0))
        with self.assertRaises(ValueError):
            ref.fit([[(-1.0, ""), (1.0, "a")]] * 5)
        np.testing.assert_array_equal(expected, ref.scores([seq]))
        self.assertGreater(
            ref.scores([[(0.0, "start"), (12.0, "unknown"), (20.0, "end")]])[0, -1], 0
        )

    def test_paired_uncertainty_rejects_population_swaps(self):
        r = [
            {"id": "a", "ap": 0.6, "windows": 1, "hits": 1, "false_alert_starts": 1},
            {"id": "b", "ap": None, "windows": 0, "hits": 0, "false_alert_starts": 3},
        ]
        res = paired_intervals(r, list(reversed(r)))
        self.assertEqual(res["mean_ap"]["delta"], 0)
        self.assertEqual(res["event_recall"]["percentile_95"], [0.0, 0.0])
        with self.assertRaises(ValueError):
            paired_intervals(r, [r[0], r[0]])
