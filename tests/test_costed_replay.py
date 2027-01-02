from functools import cache
from itertools import combinations, product

import pytest

from backend.evaluation.costed_replay import assess_costed_replay
from backend.evaluation.replay_frontier import assess_repair_frontier


def table(names, width):
    return tuple(
        frozenset(comb) for n in range(1, width + 1) for comb in combinations(names, n)
    )


def brute_force_oracle(rows, prices):
    # Unrestricted decision tree. -2 = as-yet unmeasured, -1 = known missing.
    @cache
    def completions(state):
        xs = [i for i, x in enumerate(state) if x < 0]
        fronts = set()
        for vals in product((0, 1), repeat=len(xs)):
            full = list(state)
            for idx, val in zip(xs, vals, strict=True):
                full[idx] = val
            wins = [r for r, win in zip(rows, full, strict=True) if win]
            fronts.add(frozenset(r for r in wins if not any(s < r for s in wins)))
        return fronts

    @cache
    def tree(state, seen):
        possible = completions(state)
        if (seen is None and len(possible) == 1) or (
            seen is not None and set.intersection(*map(set, possible)) - seen
        ):
            return (0, 0)
        best, worst = [], []
        for i, s in enumerate(state):
            if s != -2:
                continue
            paths = [tree(state[:i] + (v,) + state[i + 1 :], seen) for v in (0, 1)]
            positive = [p[0] for p in paths if p[0] is not None]
            if positive:
                best.append(prices[i] + min(positive))
            guaranteed = [p[1] for p in paths if p[1] is not None]
            if len(guaranteed) == 2:
                worst.append(prices[i] + max(guaranteed))
        return min(best, default=None), min(worst, default=None)

    return completions, tree


@pytest.mark.parametrize("prices", [(2, 7, 1), (100, 1, 99)])
def test_exhaustive_cost_bounds_against_independent_decision_tree(prices):
    names = ("a", "b")
    rows = table(names, 2)
    completions, tree = brute_force_oracle(rows, prices)
    for state in product((-2, -1, 0, 1), repeat=len(rows)):
        obs = {frozenset(): (False,)}
        obs.update(
            {
                r: (None if s == -1 else bool(s),)
                for r, s in zip(rows, state, strict=True)
                if s != -2
            }
        )
        costs = dict(zip(rows, prices, strict=True))
        assessment = assess_costed_replay(names, ("g",), obs, costs)
        possible = completions(state)
        verified = frozenset.intersection(*possible)
        assert set(assessment.frontier.verified_minimal) == verified
        assert set(assessment.frontier.possible_minimal) == frozenset.union(*possible)
        assert assessment.completion_cost_bounds == tree(state, None)
        assert assessment.new_witness_cost_bounds == tree(state, verified)
        assert assessment.frontier == assess_repair_frontier(names, ("g",), obs)


def test_cheapest_measured_success_closure_not_cheapest_single_measurement():
    names = tuple("abcd")
    rows = table(names, 2)
    obs = {
        frozenset(): (False,),
        frozenset("a"): (False,),
        frozenset("ab"): (True,),
        frozenset("cd"): (True,),
    }
    costs = {r: 5 for r in rows}
    costs[frozenset("c")] = costs[frozenset("d")] = 1
    result = assess_costed_replay(names, ("g",), obs, costs)
    # A lucky single successful comparison may cost one unit, and two cheap
    # missing subsets guarantee a witness. These are not costs to close every
    # alternative and not an instruction to switch the incumbent selector.
    assert result.new_witness_cost_bounds == (1, 2)
    assert result.frontier.next_replay == frozenset("b")
    assert not result.frontier.effects_authorized
    assert result.completion_cost_bounds[0] > 2


def test_unknown_receipt_and_existing_witness_do_not_establish_new_witness():
    rows = table(("a", "b"), 2)
    obs = {frozenset(): (False,), rows[0]: (False,), rows[1]: (True,), rows[2]: (None,)}
    result = assess_costed_replay(("a", "b"), ("g",), obs, {r: 1 for r in rows})
    assert result.completion_cost_bounds == (0, 0)
    assert result.new_witness_cost_bounds == (None, None)


@pytest.mark.parametrize("cost", [0, -1, True, 1.1])
def test_invalid_costs_rejected(cost):
    with pytest.raises(ValueError):
        assess_costed_replay(
            ("a",), ("g",), {frozenset(): (False,)}, {frozenset("a"): cost}
        )


def test_missing_cost_or_foreign_cost_rejected():
    for costs in ({}, {frozenset("b"): 1}, {frozenset("a"): 1, frozenset("b"): 1}):
        with pytest.raises(ValueError):
            assess_costed_replay(("a",), ("g",), {frozenset(): (False,)}, costs)
