"""Authored exact-world retention and matched comparator tests."""

from fractions import Fraction as F

import pytest
from scripts.genesis31_covariance_eval import problem
from scripts.genesis31_covariance_family import marginal

from scripts.genesis31_coefficient_family import identify, regression_only


@pytest.mark.parametrize("kind", ["stable", "sparse", "scaled"])
@pytest.mark.parametrize("i", [0, 1, 3, 6])
def test_true_graph_retained(kind, i):
    p, true, expected, _ = problem(i, kind)
    kw = {
        "complete": True,
        "causal_sufficiency": True,
        "stable_mechanism": True,
        "margin": F(1, 10),
    }
    baseline = marginal(*p, **kw)
    reg = regression_only(*p, **kw)
    out = identify(*p, **kw)
    assert true in out.feasible_graphs
    assert (
        set(out.feasible_graphs)
        <= set(reg.feasible_graphs)
        <= set(baseline.feasible_graphs)
    )
    assert all(
        a == b or a == "undetermined"
        for a, b in zip(out.statuses, expected, strict=True)
    )
    assert not out.certified


@pytest.mark.parametrize("i", [0, 1, 2])
def test_stable_parent_coefficients_jointly_restrict(i):
    p, true, expected, _ = problem(i, "stable")
    kw = {
        "complete": True,
        "causal_sufficiency": True,
        "stable_mechanism": True,
        "margin": F(1, 10),
    }
    old = marginal(*p, **kw)
    out = identify(*p, **kw)
    assert len(old.feasible_graphs) > 1
    assert out.feasible_graphs == (true,)
    assert out.statuses == expected


def test_missing_scope_withheld():
    p, _, _, _ = problem(0, "stable")
    out = identify(*p, complete=True, causal_sufficiency=True, stable_mechanism=False)
    assert out.statuses == ("undetermined",) * 3
    assert len(out.feasible_graphs) == len(p[-1])


def test_exact_gaussian_twins_still_ambiguous():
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
    assert out.statuses == ("positive", "undetermined")
    assert len(out.feasible_graphs) == 2


def test_bounded_mean_shift_withholds_near_margin():
    p, _, _, _ = problem(0, "stable")
    out = identify(
        *p,
        complete=True,
        causal_sufficiency=True,
        stable_mechanism=True,
        margin=F(1, 10),
        shift_error=[1, 1, 1],
    )
    assert out.statuses == ("undetermined",) * 3


def test_non_spd_covariance_rejected():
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
