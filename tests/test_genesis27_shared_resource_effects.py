"""Disclosed multi-window controls, not real-system unseen accuracy."""

from unittest import TestCase

from scripts.genesis26_resource_effects import infer
from scripts.genesis27_shared_resource_effects import infer_shared


def window(y, *, x=1, e=(0, 0), d=(0, 0), rb=None):
    return {
        "node_bands": ((x + d[0], x + d[1]),),
        "service_bands": y,
        "resource_bands": ((x, x),) if rb is None else rb,
        "node_drift": d, "service_drift": e, "drift_difference": None,
    }


def run(windows, *, verified=True, topology=(((1,), (1,)),), **kwargs):
    return infer_shared(
        topology, (), (1, 1), (1, 1), ((0, 1), (0, 1)), (1, 1),
        ((0, 0), (0, 0)), windows, sharing_verified=verified, **kwargs,
    )


class SharedResourceEffectsTests(TestCase):
    def test_same_extra_observation_preserves_parameter_dependence(self):
        target = window(((1, 1), None))
        calibrated = window(((1, 1), (1, 1)), e=(0, 1))
        out = run((target, calibrated))
        self.assertEqual(out["target_only"]["effect_sets"], 2)
        self.assertEqual(out["marginal_calibrated"]["effect_sets"], 2)
        self.assertEqual(out["shared"]["exact_effect"], (0, 1))
        self.assertEqual({s for _, s in out["calibration_thetas"]}, {(0, 0), (1, 1)})

    def test_unverified_sharing_never_narrows_target(self):
        out = run((window(((1, 1), None)), window(((1, 1), (1, 1)), e=(0, 1))),
                  verified=False)
        self.assertEqual(out["status"], "unverified_sharing")
        self.assertEqual(out["target_only"]["effect_sets"], 2)
        self.assertIsNone(out["shared"])
        self.assertIsNone(out["marginal_calibrated"])

    def test_contradictory_calibration_fails_closed(self):
        out = run((window(((1, 1), None)), window(((1, 1), (1, 1))),
                   window(((0, 0), (0, 0)))))
        self.assertEqual(out["target_only"]["status"], "complete")
        self.assertEqual(out["shared"]["status"], "inconsistent")
        self.assertEqual(out["marginal_calibrated"]["status"], "inconsistent")
        self.assertIsNone(out["shared"]["exact_effect"])

    def test_sham_window_does_not_identify_susceptibility(self):
        out = run((window(((1, 1), None)), window(((1, 1), (1, 1)), x=0, e=(1, 1))))
        self.assertEqual(len(out["calibration_thetas"]), 4)
        self.assertEqual(out["target_only"], out["shared"])

    def test_joint_topology_is_preserved_by_marginal_baseline(self):
        topo = (((1,), (0,)), ((0,), (1,)))
        out = run((window((None, None)), window(((1, 1), (0, 0)))), topology=topo)
        self.assertEqual(out["target_only"]["exposure_sets"], 2)
        self.assertEqual(out["marginal_calibrated"]["exact_exposure"], (0,))
        self.assertEqual(out["shared"]["exact_effect"], (0,))

    def test_target_only_matches_old_finite_relation(self):
        w = window((None, (1, 2)), x=2, e=(0, 1), d=(0, 1))
        old = infer(
            (((1,), (1,)),), (), w["node_bands"], w["service_bands"], w["resource_bands"],
            (1, 1), (1, 1), ((0, 1), (0, 1)), (1, 1), ((0, 0), (0, 0)),
            node_drift=w["node_drift"], service_drift=w["service_drift"],
        )
        out = run((window(((1, 1), (0, 0))), w), target=1)
        self.assertEqual(out["target_only"], old["joint"])

    def test_incomplete_withholds_entire_matched_comparison(self):
        out = run((window((None, None)), window((None, None))), budget=3)
        self.assertEqual(out["status"], "incomplete")
        self.assertIsNone(out["target_only"])
        self.assertIsNone(out["shared"])

    def test_window_roster_and_sharing_validation(self):
        with self.assertRaises(ValueError):
            run((window((None, None)), {"wrong": True}))
        with self.assertRaises(ValueError):
            run((window((None, None)),), verified=1)
