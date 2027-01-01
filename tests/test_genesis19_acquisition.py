"""Finite profile research controls, not production causal certifications."""

import unittest
from unittest.mock import patch

import scripts.genesis19_acquisition as a


def probe(key, cost, *supports):
    return a.Probe(key, cost, tuple(frozenset(v) for v in supports))


class AcquisitionTests(unittest.TestCase):
    def test_irrelevant_world_id_not_decision(self):
        decisions = ("direct", "direct", "shared", "shared")
        probes = (probe("irrelevant", 1, "x", "y", "x", "y"),
                  probe("contrast", 2, "a", "a", "b", "b"))
        q = a.plan(decisions, probes, reads=1, budget=2)
        self.assertEqual((q.next_probe, q.worst_labels, q.spent), ("contrast", 1, 0))
        q = a.plan(decisions, probes, reads=1, budget=2, history=(("contrast", "b"),))
        self.assertEqual((q.label, q.survivors, q.spent), ("shared", (2, 3), 2))

    def test_equivalence_blocks_even_with_budget(self):
        probes = (probe("passive", 1, "a", "a"),)
        q = a.plan(("latent", "direct"), probes, reads=1, budget=99)
        self.assertEqual((q.status, q.worst_labels, q.label), ("UNRESOLVED", 2, None))

    def test_nondeterministic_outcome_is_not_certain(self):
        p = (probe("upstream", 1, "ax", "bx"),)
        q = a.plan(("d", "s"), p, reads=1, budget=1, history=(("upstream", "x"),))
        self.assertEqual((q.status, q.survivors, q.worst_labels), ("UNRESOLVED", (0, 1), 2))

    def test_missing_costs_and_does_not_eliminate(self):
        p = (probe("snapshot", 2, "a", "b"),)
        q = a.plan(("d", "s"), p, reads=1, budget=2, history=(("snapshot", None),))
        self.assertEqual((q.status, q.spent, q.reads_used, q.survivors), ("UNRESOLVED", 2, 1, (0, 1)))

    def test_impossible_history_abstains(self):
        p = (probe("site", 3, "a", "b"),)
        q = a.plan(("d", "s"), p, reads=1, budget=3, history=(("site", "unmodeled"),))
        self.assertEqual((q.status, q.spent, q.survivors, q.label), ("CONTRADICTORY", 3, (), None))

    def test_strict_budgets_and_costs(self):
        for cost in (-2, 0, True, 1.1):
            with self.subTest(cost=cost), self.assertRaises(ValueError):
                a.plan(("x", "y"), (probe("z", cost, "a", "b"),), reads=1, budget=9)
        p = (probe("slot", 2, "a", "b"),)
        for hist in ((("slot", "a"), ("slot", "a")), (("unknown", "a"),)):
            with self.assertRaises(ValueError):
                a.plan(("x", "y"), p, reads=2, budget=6, history=hist)
        with self.assertRaises(ValueError):
            a.plan(("x", "y"), p, reads=1, budget=1, history=(("slot", None),))

    def test_search_cap_cannot_certify(self):
        with patch.object(a, "_MAX_STATES", 1):
            q = a.plan(("x", "y"), (probe("a", 1, "0", "1"),), reads=1, budget=1)
        self.assertEqual((q.status, q.label, q.worst_labels), ("SEARCH_INCOMPLETE", None, None))
