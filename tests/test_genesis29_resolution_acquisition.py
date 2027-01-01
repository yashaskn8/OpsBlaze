"""Disclosed resolution-first structural observation controls."""

from unittest import TestCase

from scripts.genesis29_resolution_acquisition import plan
from scripts.genesis28_target_control_acquisition import plan as worst_plan


def reference(**kwargs):
    return {"name": "d-ref", "kind": "demand_reference", "loading": 1,
            "noise": (0, 0), "nonexposed": True, "no_spill": True,
            "same_window": True, "calibration_verified": True, **kwargs}


def small(engine, menu, **kwargs):
    return engine(
        (((1,), (0,)),), (), ((2, 2),), ((2, 2), None), ((2, 2),),
        (1, 1), (1, 1), ((0, 1), (0, 3)), (1, 1), ((0, 0), (0, 0)),
        menu, node_drift=(0, 0), service_drift=(0, 2), **kwargs,
    )


class ResolutionAcquisitionTests(TestCase):
    def test_no_worst_case_gain_is_not_no_exact_resolution_gain(self):
        menu = [reference(noise=(-1, 1))]
        previous = small(worst_plan, menu, max_reads=1)
        new = small(plan, menu, max_reads=1)
        self.assertIsNone(previous["optimal"]["action"])
        self.assertEqual(new["optimal"]["action"], "d-ref")
        self.assertEqual(new["profile_count"], 5)
        self.assertEqual(new["optimal"]["resolved_effect_profiles"], 4)
        self.assertEqual(new["optimal"]["worst_effect"], 2)
        self.assertEqual(new["full_resolution_ceiling"][0], 4)

    def test_full_lookahead_improves_real_finite_structural_profile_coverage(self):
        menu = [
            {"name": "a-node", "kind": "node", "index": 0},
            {"name": "b-service", "kind": "service", "index": 0},
            {"name": "c-service", "kind": "service", "index": 1},
            reference(noise=(0, 1)),
        ]
        out = plan(
            (((1, 0), (1, 0), (0, 0)),), ((0, 2, 1), (1, 2, 1), (2, 1, 1)),
            [(0, 2)] * 2, [(0, 3), (0, 3), None], [None] * 2, [1] * 3,
            [1] * 3, [(0, 1)] * 3, [1] * 3, [(0, 0)] * 3, menu,
            max_strength=1, node_drift=(0, 1), service_drift=(0, 1),
            max_reads=2, budget=500000, max_profiles=3000,
        )
        self.assertEqual(out["profile_count"], 34)
        self.assertEqual(out["full_resolution_ceiling"], (26, 30, 0))
        self.assertEqual(out["optimal"]["resolved_effect_profiles"], 22)
        self.assertEqual(out["greedy"]["resolved_effect_profiles"], 4)
        self.assertEqual(out["worst_greedy"]["resolved_effect_profiles"], 4)
        self.assertEqual(out["optimal"]["profile_read_sum"], 68)
        self.assertEqual(out["greedy"]["profile_read_sum"], 68)

    def test_distinct_observable_profiles_not_duplicate_latent_worlds(self):
        out = small(plan, [reference()], max_reads=1)
        # Unexposed service susceptibility has four possible values but does
        # not multiply the number of distinct physically observable vectors.
        self.assertEqual(out["profile_count"], 2)
        self.assertEqual(out["optimal"]["resolved_effect_profiles"], 2)
        self.assertEqual(out["optimal"]["profile_read_sum"], 2)
        self.assertEqual(sum(c["profile_count"] for c in out["optimal"]["children"].values()), 2)

    def test_unverified_control_is_not_structural_profile_evidence(self):
        out = small(plan, [reference(no_spill=False)], max_reads=2)
        self.assertEqual(out["unavailable_actions"], ("d-ref",))
        self.assertEqual(out["profile_count"], 1)
        self.assertEqual(out["optimal"]["resolved_effect_profiles"], 0)
        self.assertIsNone(out["optimal"]["action"])

    def test_profile_bound_withholds_all_policies(self):
        out = small(plan, [reference(noise=(-1, 1))], max_reads=2, max_profiles=1)
        self.assertEqual(out["status"], "incomplete")
        self.assertIsNone(out["profile_count"])
        for k in ("optimal", "greedy", "worst_greedy"):
            self.assertIsNone(out[k])
