"""Authored interval soundness and scope controls."""

from fractions import Fraction as F
from itertools import product

import pytest

from scripts.genesis31_covariance_eval import problem
from scripts.genesis31_covariance_family import (
    _contract,
    _range,
    contract_only,
    identify,
    marginal,
)


@pytest.mark.parametrize("kind", ["sparse", "stable", "scaled"])
@pytest.mark.parametrize("i", [0, 1, 4])
def test_known_world_retained(kind, i):
    p, true, expected, worlds = problem(i, kind)
    for C, E, S in zip(p[0], p[1], worlds, strict=True):
        assert all(
            abs(C[j][k] - S[j][k]) <= E[j][k]
            for j, k in product(range(len(S)), repeat=2)
        )
    kw = {
        "complete": True,
        "causal_sufficiency": True,
        "stable_mechanism": True,
        "margin": F(1, 10),
        "max_leaves": 8,
    }
    prior = marginal(*p, **kw)
    contracted = contract_only(*p, **kw)
    out = identify(*p, **kw)
    assert true in out.feasible_graphs
    assert (
        set(out.feasible_graphs)
        <= set(contracted.feasible_graphs)
        <= set(prior.feasible_graphs)
    )
    assert all(
        a == b or a == "undetermined"
        for a, b in zip(out.statuses, expected, strict=True)
    )
    assert not out.certified


def test_even_power_interval_crosses_zero():
    assert _range({(0, 0): F(1)}, [(F(-2), F(1))]) == (F(0), F(4))


def test_contractor_preserves_actual_root():
    # x*y - 1 = 0, y in [2,4], x in [0,2].
    eq = [{(0, 1): F(1), (): F(-1)}]
    parts = [(0, {(1,): F(1)}, {(): F(-1)})]
    out = _contract(eq, [], parts, [(F(0), F(2)), (F(2), F(4))])
    assert out[0] == (F(1, 4), F(1, 2))


@pytest.mark.parametrize("flag", ["complete", "causal_sufficiency", "stable_mechanism"])
def test_unsupported_scope(flag):
    p, _, _, _ = problem(1, "stable")
    kw = {"complete": True, "causal_sufficiency": True, "stable_mechanism": True}
    kw[flag] = False
    out = identify(*p, **kw)
    assert out.statuses == ("undetermined",) * 3
    assert len(out.feasible_graphs) == len(p[-1])


def test_exact_gaussian_identical_scaling_ambiguity():
    S = [[F(1), F(1, 2)], [F(1, 2), F(5, 4)]]
    R = [[2 * v for v in row] for row in S]
    E = [[0, 0], [0, 0]]
    p = ([S, R], [E, E], [1, F(1, 2)], [[(0, 1)], [(1, 0)]])
    out = identify(
        *p,
        complete=True,
        causal_sufficiency=True,
        stable_mechanism=True,
        margin=F(1, 10),
    )
    assert len(out.feasible_graphs) == 2
    assert out.statuses == ("positive", "undetermined")


def test_inconsistent_symmetric_budgets_withheld():
    out = identify(
        [[[1, 0], [1, 1]]],
        [[[0, 0], [0, 0]]],
        [0, 0],
        [[]],
        complete=True,
        causal_sufficiency=True,
        stable_mechanism=True,
    )
    assert out.disposition == "inconsistent_symmetric_covariance_budget"
    assert not out.complete_support


def test_non_spd_world_rejected_conservatively():
    out = identify(
        [[[1, 2], [2, 1]]],
        [[[0, 0], [0, 0]]],
        [0, 0],
        [[(0, 1)], [(1, 0)]],
        complete=True,
        causal_sufficiency=True,
        stable_mechanism=True,
    )
    assert not out.feasible_graphs
    assert not out.complete_support


def test_budget_guard_strict_integer():
    p, _, _, _ = problem(1, "stable")
    with pytest.raises(ValueError, match="integer"):
        identify(
            *p,
            complete=True,
            causal_sufficiency=True,
            stable_mechanism=True,
            max_leaves=True,
        )
