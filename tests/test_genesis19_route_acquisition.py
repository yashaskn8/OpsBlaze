import unittest

from scripts.genesis19_acquisition import Probe, plan
from scripts.genesis19_route_acquisition import PathRead, choose_path


class RouteAcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.menu = (PathRead("same", 1, (1, 1), (0,)), PathRead("contrast", 1, (1, 0), (0,)))
        self.opts = dict(minimum_effect=1,maximum_effect=1,max_faults=2,intercept_limit=1,
                         measurement_error=0,hypothesis_budget=4,reads=1,budget=1,
                         basis="A/rev1/ticks",menu_basis="A/rev1/ticks")

    def run_model(self, **kwargs):
        return choose_path(((0, 0), (1, 1)), (0, 1), (0, 1), self.menu, **(self.opts | kwargs))

    def test_contrast_not_duplicate_and_no_read_performed(self):
        q = self.run_model()
        self.assertEqual(q.feasible, ((0,), (1,)))
        self.assertEqual(q.probes[0].supports[0], q.probes[0].supports[1])
        self.assertTrue(q.probes[1].supports[0].isdisjoint(q.probes[1].supports[1]))
        self.assertEqual((q.recommendation.next_probe,q.recommendation.spent), ("contrast",0))

    def test_interval_error_changes_support(self):
        q = self.run_model(measurement_error=1)
        self.assertTrue(q.probes[1].supports[0] & q.probes[1].supports[1])
        self.assertEqual(q.recommendation.worst_labels, 2)

    def test_enumeration_limit_abstains(self):
        q = self.run_model(hypothesis_budget=1)
        self.assertEqual((q.status, q.probes, q.recommendation), ("incomplete", (), None))

    def test_mismatched_basis_does_not_infer(self):
        with self.assertRaises(ValueError):
            self.run_model(menu_basis="A/rev2/ticks")
        with self.assertRaises(ValueError):
            self.run_model(menu_basis="B/rev1/milliseconds")

    def test_outage_allowance_and_redundancy(self):
        models = ("direct", "latent")
        p = (Probe("x",1,(frozenset("a"),frozenset("b"))),
             Probe("y",1,(frozenset("c"),frozenset("d"))))
        self.assertEqual(plan(models,p,reads=1,budget=1,additional_outages=1).worst_labels,2)
        self.assertEqual(plan(models,p,reads=2,budget=2,additional_outages=1).worst_labels,1)
        self.assertEqual(plan(models,p,reads=2,budget=2,history=(("x",None),),
                              additional_outages=0).worst_labels,1)
        with self.assertRaises(ValueError):
            plan(models,p,reads=1,budget=1,additional_outages=True)


if __name__ == "__main__":
    unittest.main()
