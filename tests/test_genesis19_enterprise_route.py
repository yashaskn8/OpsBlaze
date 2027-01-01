"""Deterministic tests independent of external datasets or packages."""
import itertools
import random
import unittest

from scripts.genesis19_enterprise_rank import consensus
from scripts.genesis19_enterprise_route import bounded_route_origins


def brute(rows, lo, hi):
    ok = set()
    for values in itertools.product(range(4), repeat=len(rows[0])):
        key = tuple(index for index, value in enumerate(values) if value)
        if len(key) > 2:
            continue
        for drift in range(4):
            y = [drift + sum(x * v for x, v in zip(row, values)) for row in rows]
            if all(low <= obs <= high for low, obs, high in zip(lo, y, hi)):
                ok.add(key)
                break
    return ok


class TestRouteInverse(unittest.TestCase):
    @staticmethod
    def run_case(rows,lo,hi,**extras):
        return bounded_route_origins(rows,lo,hi,minimum_effect=1,maximum_effect=3,intercept_limit=3,**extras)

    def test_equivalent_columns_keep_both_origins(self):
        obs = self.run_case([[0,0],[1,1]], [0,1], [0,1])
        self.assertEqual(obs.possible_supports, ((0,), (1,)))

    def test_pair_not_identity_of_two_alternatives(self):
        obs = self.run_case([[0,0],[1,0],[0,1]], [0,2,3], [0,2,3])
        self.assertEqual(obs.possible_supports, ((0,1),))

    def test_no_fault_outside_model_and_incomplete_are_distinct(self):
        rows=[[0,0],[1,0],[0,1]]
        self.assertEqual(self.run_case(rows,[1,1,1],[1,1,1]).possible_supports,((),))
        self.assertEqual(self.run_case(rows,[0,0,15],[0,0,15]).status,"inconsistent")
        r=self.run_case(rows,[1,1,1],[1,1,1],hypothesis_budget=3)
        self.assertEqual((r.status,r.hypotheses_examined,r.possible_supports),("incomplete",0,()))

    def test_optical_alias_with_common_drift(self):
        # A fully traversed resource could instead be a change in common baseline.
        r=self.run_case([[1],[1]],[2,2],[2,2])
        self.assertEqual(r.possible_supports,((),(0,)))

    def test_empty_and_malformed_input_not_zero_routed(self):
        for rows,lo,hi in [([],[],[]),([[1],[1,0]],[0,0],[0,0]),([[1]],[1],[0]),([[1.0]],[0],[1]),([[2]],[0],[2])]:
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    self.run_case(rows,lo,hi)

    def test_development_oracle_and_monotonicity(self):
        rng=random.Random(242061)
        for _ in range(75):
            rows=[[rng.randint(0,1) for _ in range(3)] for _ in range(5)]
            lo=[rng.randint(0,5) for _ in rows]
            hi=[x+rng.randint(0,2) for x in lo]
            exact=set(self.run_case(rows,lo,hi).possible_supports)
            self.assertEqual(exact,brute(rows,lo,hi))
            wider=set(self.run_case(rows,[x-1 for x in lo],[x+1 for x in hi]).possible_supports)
            self.assertLessEqual(exact,wider)


class TestConsensus(unittest.TestCase):
    def test_identical_views_add_no_vote(self):
        a,b,c=("x","y","z"),("y","x","m"),("z","x","y")
        self.assertEqual(consensus(a,b,c),consensus(a,b,c,c,c))

    def test_duplicate_candidate_invalid(self):
        with self.assertRaises(ValueError):
            consensus(("x","x"))


if __name__ == "__main__":
    unittest.main()
