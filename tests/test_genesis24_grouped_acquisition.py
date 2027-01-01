"""Disclosed planner semantics, not independent field evidence."""
from itertools import product
from unittest import TestCase

from scripts.genesis23_spillover_worlds import World
from scripts.genesis24_grouped_acquisition import filter_worlds, plan


def w(exposure, origin, node, interval=(0, 1)):
    return World(exposure, origin, tuple(0 for _ in node), node, (interval,))


class GroupedPlannerTests(TestCase):
    def test_exact_group_single_collection_cost(self):
        ws = (w((), (), (0, 0)), w((1,), (0,), (1, 0)), w((2,), (1,), (0, 1)))
        menu = (("a", 1, (("node", 0),)), ("b", 1, (("node", 1),)),
                ("group", 1, (("node", 0), ("node", 1))))
        result = plan(ws, menu, max_cost=1)["optimal"]
        self.assertEqual(result["action"], "group")
        self.assertEqual((result["worst_exposure"], result["worst_origins"], result["max_cost"]), (1, 1, 1))
        self.assertEqual(set(result["children"]), {(0, 0), (1, 0), (0, 1)})

    def test_longer_horizon_unlocks_redundancy(self):
        # Abstract conditional model: each measurement individually—and any
        # pair—admits both targets. Three exact readings resolve them.
        ws = tuple(w((sum(bits) % 2,), (sum(bits) % 2,), bits)
                   for bits in product(range(2), repeat=3))
        menu = tuple((str(i), 1, (("node", i),)) for i in range(3))
        result = plan(ws, menu, max_cost=3)
        self.assertEqual((result["optimal"]["worst_exposure"], result["optimal"]["max_cost"]), (1, 3))
        self.assertEqual((result["receding_two"]["worst_exposure"], result["receding_two"]["max_cost"]), (2, 0))

    def test_joint_observation_constrains_same_world(self):
        ws = (w((1,), (), (0, 1), (0, 2)), w((2,), (1,), (1, 0), (1, 3)))
        selected = filter_worlds(ws, (("node", 1), ("service", 0)), (1, 2))
        self.assertEqual(selected, (w((1,), (), (0, 1), (2, 2)),))
        self.assertEqual(filter_worlds(ws, (("node", 1), ("service", 0)), (1, 3)), ())

    def test_different_budgets_and_overlapping_measurements(self):
        ws = (w((0,), (0,), (0, 0)), w((1,), (1,), (0, 1)), w((2,), (2,), (1, 0)))
        menu = (("pair", 3, (("node", 0), ("node", 1))),
                ("a", 1, (("node", 0),)), ("b", 1, (("node", 1),)))
        result = plan(ws, menu, max_cost=3)["optimal"]
        self.assertNotEqual(result["action"], "pair")
        self.assertEqual(result["max_cost"], 2)
        self.assertEqual(result["worst_exposure"], 1)

    def test_invalid_preconditions_and_incomplete(self):
        ws = (w((), (), (0,)), w((1,), (0,), (1,)))
        menu = (("a", 1, (("node", 0),)),)
        result = plan(ws, menu, max_cost=1, planning_budget=0)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["optimal"])
        self.assertIsNone(result["receding_two"])
        self.assertIsNone(result["width"])
        self.assertEqual(plan(None, menu)["status"], "incomplete")
        self.assertEqual(plan((), menu)["status"], "inconsistent")
        self.assertEqual(plan(ws, menu, max_cost=0)["optimal"]["max_cost"], 0)
        with self.assertRaises(ValueError):
            plan(ws, (("x", 1, (("node", 1),)),))
        with self.assertRaises(ValueError):
            filter_worlds(ws, (("node", 0),), ())
        with self.assertRaises(ValueError):
            plan(ws, (("x", 1, (("node", 0), ("node", 0))),))

    def test_global_coordinatewise_bounds_not_branch_local_lexicographic(self):
        from scripts.genesis23_spillover_worlds import worlds, plan as old_plan

        ws = worlds(
            (((1, 1, 1), (0, 0, 0), (1, 1, 0), (1, 0, 1)),
             ((0, 1, 1), (0, 0, 0), (0, 0, 0), (0, 1, 0))),
            ((3, 0, 1), (3, 2, 2)),
            [(0, 2)] * 3, [(0, 3)] * 4, [None] * 3, [2, 1, 1, 1],
            max_strength=2, node_drift=(0, 1), service_drift=(0, 1),
            drift_difference=(-1, 1),
        )
        self.assertEqual(len(ws), 84)
        old_menu = tuple((kind, i, 1) for kind, n in (("node", 3), ("resource", 3), ("service", 4))
                         for i in range(n))
        new_menu = tuple((f"{kind}-{i}", cost, ((kind, i),)) for kind, i, cost in old_menu)
        prior = old_plan(ws, old_menu, max_cost=2)
        improved = plan(ws, new_menu, max_cost=2)["optimal"]
        self.assertEqual((prior["worst_exposure"], prior["worst_origins"]), (3, 3))
        self.assertEqual((improved["worst_exposure"], improved["worst_origins"]), (3, 2))
