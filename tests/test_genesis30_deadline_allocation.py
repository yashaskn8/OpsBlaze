"""Disclosed conditional planning, workload and leakage controls."""

from itertools import product
from unittest import TestCase

import numpy as np

from scripts.genesis20_warning_queue import assess, queue
from scripts.genesis30_deadline_allocation import allocate


class DeadlineAllocationTests(TestCase):
    def test_imminent_low_mass_and_deferrable_high_mass(self):
        ids = np.array([0, 1, 2, 1, 2, 1, 2, 3])
        day = np.array([0, 0, 0, 1, 1, 2, 2, 2])
        p = np.array([
            [.08, 0., 0.], [0., 0., .10], [.001, 0., 0.],
            [0., .10, 0.], [.001, 0., 0.], [.10, 0., 0.], [.001, 0., 0.], [.001, 0., 0.],
        ])
        slots = [1, 1, 1, 0, 0, 0]
        y = np.array([1, 1, 0, 1, 0, 1, 0, 0])
        lead = np.array([1, 3, 0, 2, 0, 1, 0, 0])
        risk = queue(ids, day, ids, p.sum(1), np.zeros(len(ids)), slots)
        result = allocate(ids, day, ids, p, slots)
        self.assertEqual(result["issued_by_day"].tolist(), [1, 1, 1, 0, 0, 0])
        self.assertEqual(len(risk), len(result["issued"]))
        self.assertEqual(ids[result["issued"]][[0,2]].tolist(), [0, 1])
        self.assertEqual(assess(ids, risk, y, lead, [0, 1])[0]["unique_hits"], 1)
        self.assertEqual(assess(ids, result["issued"], y, lead, [0, 1])[0]["unique_hits"], 2)

    def test_disappearance_before_hypothetical_slot_can_remove_deferred_hit(self):
        # A roster prediction is a conditional scenario, not knowledge that a
        # device will be observable tomorrow. B is absent on its last issue day.
        ids = np.array([0, 1, 2, 1, 2, 2, 3])
        day = np.array([0, 0, 0, 1, 1, 2, 2])
        p = np.array([
            [.08, 0., 0.], [0., 0., .10], [.001, 0., 0.],
            [0., .10, 0.], [.001, 0., 0.], [.001, 0., 0.], [.001, 0., 0.],
        ])
        slots = [1, 1, 1, 0, 0, 0]
        y = np.array([1, 1, 0, 1, 0, 0, 0])
        lead = np.array([1, 3, 0, 2, 0, 0, 0])
        base = queue(ids, day, ids, p.sum(1), np.zeros(len(ids)), slots)
        out = allocate(ids, day, ids, p, slots)["issued"]
        self.assertEqual(len(base), len(out))
        self.assertEqual(assess(ids, base, y, lead, [0, 1])[1].tolist(), [False, True])
        self.assertEqual(assess(ids, out, y, lead, [0, 1])[1].tolist(), [True, False])

    def test_exact_small_assignment_and_safe_tail_pruning(self):
        rng = np.random.default_rng(17)
        for _ in range(8):
            n, h, b = 7, 3, 1  # n>total slots, pruning active
            mass = rng.uniform(0.0, .2, size=(n, h))
            result = allocate(np.arange(n), np.zeros(n, int), np.arange(n), mass, [b])
            suffix = np.cumsum(mass[:, ::-1], axis=1)[:, ::-1]
            best = max(
                sum(suffix[i, k] for i, k in enumerate(assign) if k >= 0)
                for assign in product(range(-1, h), repeat=n)
                if assign.count(0) == b and all(assign.count(j) <= b for j in range(1, h))
            )
            self.assertAlmostEqual(result["planned_value_by_day"][0], best, places=12)

    def test_prefix_invariance_and_permutation_independence(self):
        rng = np.random.default_rng(52)
        n, days = 18, 7
        ids = np.tile(np.arange(n), days)
        day = np.repeat(np.arange(days), n)
        ties = n - ids
        mass = rng.integers(0, 3, size=(len(ids), 3)) / 8.
        slots = np.array([2] * days)

        def go(i, d, t, m, s):
            at = allocate(i, d, t, m, s)["issued"]
            return tuple(zip(d[at], i[at], strict=True))

        full = go(ids, day, ties, mass, slots)
        cut = day < 4
        prefix = go(ids[cut], day[cut], ties[cut], mass[cut], slots[:4])
        self.assertEqual(prefix, tuple(a for a in full if a[0] < 4))
        ix = rng.permutation(len(ids))
        self.assertEqual(full, go(ids[ix], day[ix], ties[ix], mass[ix], slots))
        modified = mass.copy()
        modified[~cut] = 0.0
        later_slots = slots.copy()
        later_slots[4:] = 0
        other = go(ids, day, ties, modified, later_slots)
        self.assertEqual(prefix, tuple(a for a in other if a[0] < 4))

    def test_cooldown_and_sparse_external_ids(self):
        ids = np.array([10**12]*7)
        day = np.arange(7)
        out = allocate(ids, day, ids, np.full((7,3), .05), [1]*7)
        self.assertEqual(day[out["issued"]].tolist(), [0,3,6])
        self.assertEqual(out["issued_by_day"].tolist(), [1,0,0,1,0,0,1])

    def test_single_day_horizon_equivalent_ranking_selection(self):
        ids = np.arange(5)
        day = np.zeros(5,int)
        scores = np.array([.03,.02,.18,.1,.06])
        expected = queue(ids, day, ids, scores, np.zeros(5), [2], horizon=1)
        actual = allocate(ids, day, ids, scores[:,None], [2], horizon=1)
        self.assertEqual(set(expected), set(actual["issued"]))

    def test_incomplete_and_invalid_mass(self):
        ids = np.arange(2)
        day = np.zeros(2,int)
        out = allocate(ids, day, ids, np.full((2,3),.1), [1], max_cells=0)
        self.assertEqual(out["status"], "incomplete")
        self.assertIsNone(out["issued"])
        with self.assertRaises(ValueError):
            allocate(ids, day, ids, np.full((2,3),.5), [1])
        with self.assertRaises(ValueError):
            allocate(ids, day, ids, np.array([[.1,0.,-.1],[.1,0.,0.]]), [1])
