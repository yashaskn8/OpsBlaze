import itertools
import unittest

import numpy as np
from scripts.genesis21_resource_relation import solve


class RelationalModelTests(unittest.TestCase):
    def test_origin_ambiguous_but_victim_set_resolved(self):
        q = solve(
            [[[1, 1], [0, 0]]],
            [None, None],
            [(1, 1), (0, 0)],
            [1, 1],
            max_strength=1,
            max_faults=1,
            drift_bounds=(0, 0),
        )
        self.assertEqual(q.exact_victims, (0,))
        self.assertEqual(q.origin_supports, ((0,), (1,)))

    def test_topology_uncertainty_is_not_unique_assignment(self):
        q = solve(
            [[[1, 0], [0, 1]], [[0, 1], [1, 0]]],
            [(1, 1), (0, 0)],
            [None, None],
            [1, 1],
            max_strength=1,
            drift_bounds=(0, 0),
        )
        self.assertEqual(q.possible_victims, (0, 1))
        self.assertEqual(q.necessary_victims, ())
        self.assertIsNone(q.exact_victims)

    def test_missing_is_not_zero_and_inconsistent_is_not_healthy(self):
        q = solve([[[1]]], [None], [None], [1], drift_bounds=(0, 0))
        self.assertIsNone(q.exact_victims)
        self.assertIn((), q.origin_supports)
        bad = solve([[[1]]], [(0, 0)], [(1, 1)], [1], drift_bounds=(0, 0))
        self.assertEqual(bad.status, "inconsistent")
        self.assertIsNone(bad.exact_victims)
        null = solve([[[1]]], [(0, 0)], [(0, 0)], [1], drift_bounds=(0, 0))
        self.assertEqual(null.exact_victims, ())

    def test_budget_fails_closed(self):
        q = solve([[[1, 1, 1]]], [None] * 3, [None], [1], max_strength=3, budget=2)
        self.assertEqual(q.status, "incomplete")
        self.assertEqual(q.states_examined, 0)
        self.assertIsNone(q.exact_victims)

    def test_complete_world_enumeration_matches_exhaustive(self):
        rng = np.random.default_rng(63)
        for _ in range(50):
            top = [rng.integers(0, 2, size=(4, 4)).tolist() for j in range(2)]
            rb = [
                None
                if rng.random() < 0.45
                else tuple(sorted(rng.integers(-1, 4, size=2)))
                for j in range(4)
            ]
            sb = [
                None
                if rng.random() < 0.45
                else tuple(sorted(rng.integers(-1, 5, size=2)))
                for j in range(4)
            ]
            th = rng.integers(1, 4, size=4)
            found = []
            supports = set()
            for a, x, d in itertools.product(
                top, itertools.product(range(3), repeat=4), range(-1, 3)
            ):
                if np.count_nonzero(x) > 2:
                    continue
                p = np.array(a) @ x
                if not all(
                    b is None or b[0] <= v + d <= b[1]
                    for b, v in zip(rb, x, strict=True)
                ):
                    continue
                if not all(
                    b is None or b[0] <= v + d <= b[1]
                    for b, v in zip(sb, p, strict=True)
                ):
                    continue
                found.append(set(np.flatnonzero(p >= th)))
                supports.add(tuple(np.flatnonzero(x)))
            q = solve(top, rb, sb, th, max_strength=2, drift_bounds=(-1, 2))
            if not found:
                self.assertEqual(q.status, "inconsistent")
                continue
            self.assertEqual(q.possible_victims, tuple(sorted(set.union(*found))))
            self.assertEqual(
                q.necessary_victims, tuple(sorted(set.intersection(*found)))
            )
            self.assertEqual(set(q.origin_supports), supports)
