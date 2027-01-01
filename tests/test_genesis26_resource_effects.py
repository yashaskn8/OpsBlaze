"""Disclosed finite model controls; no real deployment accuracy claim."""

from unittest import TestCase

from scripts.genesis26_resource_effects import infer


def simple(topology, services, susceptibility, *, nodes=((2, 2),), resource=((2, 2),),
           edges=(), loading=(1, 1), service_drift=(0, 0), budget=200000):
    return infer(
        topology, edges, nodes, services, resource, (1, 1), (1, 1),
        susceptibility, loading, ((0, 0), (0, 0)), node_drift=(0, 0),
        service_drift=service_drift, budget=budget,
    )


class ResourceEffectTests(TestCase):
    def test_exposed_but_response_zero_not_harmed(self):
        out = simple((((1,), (0,)),), ((0, 0), (0, 0)), ((0, 0), (1, 1)))["joint"]
        self.assertEqual(out["exact_exposure"], (0,))
        self.assertEqual(out["exact_origin"], (0,))
        self.assertEqual(out["exact_effect"], ())

    def test_transport_can_affect_nonmember(self):
        out = simple((((1,), (0,)),), ((2, 2), (1, 1)), ((1, 1), (1, 1)),
                     edges=((0, 1, 1),))["joint"]
        self.assertEqual(out["exact_exposure"], (0,))
        self.assertEqual(out["exact_effect"], (0, 1))

    def test_no_resource_pressure_even_with_positive_demand(self):
        out = simple((((1,), (0,)),), ((1, 1), (2, 2)), ((1, 3), (1, 3)),
                     nodes=((0, 0),), resource=((0, 0),), loading=(1, 2),
                     service_drift=(1, 1))["joint"]
        self.assertEqual(out["exact_exposure"], ())
        self.assertEqual(out["exact_origin"], ())
        self.assertEqual(out["exact_effect"], ())

    def test_control_service_identifies_shared_demand_not_membership(self):
        out = simple((((1,), (0,)),), ((2, 2), (0, 0)), ((0, 1), (1, 1)),
                     service_drift=(0, 2))
        self.assertEqual(out["factorized"]["effect_sets"], 2)
        self.assertIsNone(out["factorized"]["exact_effect"])
        self.assertEqual(out["joint"]["exact_effect"], (0,))

    def test_conflicting_service_measurements_not_jointly_compatible(self):
        out = simple((((1,), (0,)),), ((0, 0), (1, 1)), ((0, 0), (1, 1)),
                     service_drift=(0, 1))
        self.assertEqual(out["factorized"]["status"], "complete")
        self.assertEqual(out["joint"]["status"], "inconsistent")
        self.assertIsNone(out["joint"]["exact_effect"])

    def test_unknown_susceptibility_keeps_harm_uncertain(self):
        out = simple((((1,), (0,)),), (None, None), ((0, 1), (1, 1)))["joint"]
        self.assertEqual(out["exact_exposure"], (0,))
        self.assertEqual(out["possible_effect"], (0,))
        self.assertEqual(out["necessary_effect"], ())
        self.assertIsNone(out["exact_effect"])

    def test_topology_alias_not_arbitrarily_selected(self):
        out = simple((((1,), (0,)), ((0,), (1,))), (None, None), ((1, 1), (1, 1)))["joint"]
        self.assertEqual(out["exposure_sets"], 2)
        self.assertEqual(out["effect_sets"], 2)
        self.assertEqual(out["exact_origin"], (0,))
        self.assertIsNone(out["exact_effect"])

    def test_incomplete_never_publishes_partial_projection(self):
        out = simple((((1,), (0,)),), (None, None), ((0, 3), (0, 3)), budget=1)
        self.assertEqual(out["status"], "incomplete")
        self.assertIsNone(out["joint"])
        self.assertIsNone(out["factorized"])

    def test_unknown_effect_domains_rejected(self):
        with self.assertRaises(ValueError):
            simple((((1,), (0,)),), (None, None), ((0, 4), (1, 1)))
        with self.assertRaises(ValueError):
            simple((((1,), (0,)),), (None, None), ((0, 3), (0, 3)),
                   edges=((0, 0, 1),))
