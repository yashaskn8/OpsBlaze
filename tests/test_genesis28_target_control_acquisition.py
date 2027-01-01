"""Disclosed exact observable controls, not real-deployment accuracy."""

from unittest import TestCase

from scripts.genesis28_target_control_acquisition import State, _condition, plan


def ref(**overrides):
    return {
        "name": "z-ref", "kind": "demand_reference", "loading": 1, "noise": (0, 0),
        "nonexposed": True, "no_spill": True, "same_window": True,
        "calibration_verified": True, **overrides,
    }


def run(menu, *, edges=(), service=((2, 2), None), sus=((0, 1), (1, 1)),
        noise=((0, 0), (-1, 1)), service_drift=(0, 2), max_reads=1, **kwargs):
    return plan(
        (((1,), (0,)),), edges, ((2, 2),), service, ((2, 2),), (1, 1),
        (1, 1), sus, (1, 1), noise, menu, node_drift=(0, 0),
        service_drift=service_drift, max_reads=max_reads, **kwargs,
    )


class TargetControlsTests(TestCase):
    def test_reference_read_outcomes_not_selected_ahead_of_measurement(self):
        out = run(({"name": "a-service", "kind": "service", "index": 1}, ref()))
        self.assertEqual(out["before"]["effect_sets"], 2)
        self.assertEqual(out["optimal"]["action"], "z-ref")
        self.assertEqual(out["optimal"]["worst_effect"], 1)
        # Both possible control outcomes retained; they support different effects.
        child = out["optimal"]["children"]
        self.assertEqual(set(child), {0, 2})
        self.assertEqual(child[0]["projection"]["exact_effect"], (0,))
        self.assertEqual(child[2]["projection"]["exact_effect"], ())
        self.assertEqual(out["arbitrary"]["worst_effect"], 2)

    def test_known_stable_response_still_has_transient_spill_ambiguity(self):
        out = run((ref(),), edges=((0, 1, 1),), service=((2, 3), (1, 1)),
                  sus=((1, 1), (1, 1)), noise=((0, 0), (0, 0)),
                  service_drift=(0, 1))
        self.assertEqual(out["before"]["effect_sets"], 2)
        self.assertEqual(out["optimal"]["children"][0]["projection"]["exact_effect"], (0, 1))
        self.assertEqual(out["optimal"]["children"][1]["projection"]["exact_effect"], (0,))

    def test_unverified_no_spill_and_same_window_not_just_name(self):
        for key in ("nonexposed", "no_spill", "same_window", "calibration_verified"):
            out = run((ref(**{key: False}),))
            self.assertEqual(out["unavailable_actions"], ("z-ref",))
            self.assertIsNone(out["optimal"]["action"])
            self.assertEqual(out["before"], out["optimal"]["projection"])

    def test_noisy_reference_may_not_resolve_effect(self):
        out = run((ref(noise=(-1, 1)),))
        self.assertEqual(out["optimal"]["worst_effect"], 2)
        self.assertIsNone(out["optimal"]["action"])  # no worst-case gain

    def test_integer_control_inverse_with_negative_values(self):
        s = State(((0, 1),), (None,), (None,), (-2, 2), (-2, 2), None)
        conditioned = _condition(s, ("demand_reference", 0, 2, (-1, 1)), -3)
        self.assertEqual(conditioned.service_drift, (-2, -1))
        self.assertEqual(conditioned.node_drift, s.node_drift)

    def test_no_oracle_effect_read(self):
        with self.assertRaises(ValueError):
            run(({"name": "effect", "kind": "effect", "index": 0},))

    def test_incomplete_no_partially_qualified_policies(self):
        out = run((ref(),), budget=1)
        self.assertEqual(out["status"], "incomplete")
        self.assertIsNone(out["optimal"])
        self.assertIsNone(out["greedy"])
        self.assertIsNone(out["arbitrary"])
