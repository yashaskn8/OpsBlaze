"""Authored checks for exact graph-family narrowing and scope preservation."""

from fractions import Fraction as F

import numpy as np
import pytest
from scripts.genesis29_residual_cumulants import identify as fourth_only

from scripts.genesis30_multiregime_cumulants import (
    identify,
    independent_regimes,
    marginal_sixth,
)
from scripts.genesis30_multiregime_eval import problem


@pytest.mark.parametrize("n", [2, 3])
def test_fourth_zero_nongaussian(n):
    p, kw, true, expected = problem(n, 1, "sixth")
    base = fourth_only(*p, complete=True, causal_sufficiency=True)
    cand = identify(*p, **kw)
    assert len(base.feasible_graphs) > 1
    assert cand.feasible_graphs == (true,)
    assert cand.statuses == expected
    assert not cand.certified


@pytest.mark.parametrize("n", [2, 3])
def test_stable_regimes_discriminate_gaussian(n):
    p, kw, true, expected = problem(n, 2, "regulated_gaussian")
    independent = independent_regimes(*p, **kw)
    out = identify(*p, **kw)
    assert len(independent.feasible_graphs) > 1
    assert out.feasible_graphs == (true,)
    assert out.statuses == expected
    assert out.rejected_invariance > 0


@pytest.mark.parametrize("n", [2, 3])
def test_common_gaussian_scaling_never_identifies(n):
    p, kw, true, _ = problem(n, 1, "scaled_gaussian")
    out = identify(*p, **kw)
    assert len(out.feasible_graphs) > 1
    assert true in out.feasible_graphs
    assert out.rejected_invariance == 0
    assert not out.certified


@pytest.mark.parametrize("flag", ["stable_mechanism", "causal_sufficiency", "complete"])
def test_missing_scope(flag):
    p, kw, _, _ = problem(2, 0, "regulated_gaussian")
    kw[flag] = False
    out = identify(*p, **kw)
    assert out.statuses == ("undetermined",) * 2
    assert len(out.feasible_graphs) == 2
    assert not out.certified


@pytest.mark.parametrize("i", range(8))
def test_bounded_sixth_never_excludes_true_graph(i):
    p, kw, true, expected = problem(2 + i % 2, i, "noisy_sixth")
    out = identify(*p, **kw)
    less = marginal_sixth(*p, **kw)
    assert true in out.feasible_graphs
    assert set(out.feasible_graphs) <= set(less.feasible_graphs)
    assert all(
        a == b or a == "undetermined"
        for a, b in zip(out.statuses, expected, strict=True)
    )


def test_negative_sixth_error_invalid():
    p, kw, _, _ = problem(2, 1, "sixth")
    kw["sixth_error"][0, 0, 0, 0, 0, 0] = -1
    with pytest.raises(ValueError, match="nonnegative"):
        identify(*p, **kw)


def test_inconsistent_sixth_symmetry_withheld():
    p, kw, _, _ = problem(2, 1, "sixth")
    kw["sixth"][1, 0, 0, 0, 0, 0] += 1
    out = identify(*p, **kw)
    assert out.disposition == "inconsistent_sixth_tensor_budget"
    assert out.statuses == ("undetermined",) * 2


def test_missing_sixth_budget_rejected():
    p, kw, _, _ = problem(2, 1, "sixth")
    kw["sixth_error"] = None
    with pytest.raises(ValueError, match="required together"):
        identify(*p, **kw)


def test_no_extra_information_exactly_matches_previous():
    p, kw, _, _ = problem(3, 1, "mixed")
    kw["sixth"] = kw["sixth_error"] = None
    out = identify(*p, **kw)
    base = fourth_only(*p, complete=True, causal_sufficiency=True, margin=kw["margin"])
    assert out.statuses == base.statuses
    assert out.feasible_graphs == base.feasible_graphs


def test_changed_coefficient_without_stability_declaration_withheld():
    p, kw, _, _ = problem(2, 1, "regime")
    kw["regime_covariances"] = [[[1, F(1, 3)], [F(1, 3), F(10, 9)]]]
    kw["stable_mechanism"] = False
    out = identify(*p, **kw)
    assert out.statuses == ("undetermined",) * 2
    assert not out.certified


def test_exact_gaussian_twins_even_with_scaled_regimes():
    # Two genuinely distinct causal worlds, exactly same observations:
    # X -> Y, coefficient 1/2; reverse Y -> X coefficient 2/5.
    # Each world generates same joint Gaussian fourth/sixth zero and
    # same observed mean shift (1,1/2), but local shifts differ.
    from scripts.genesis29_residual_cumulants import _residual_model

    S = [[F(1), F(1, 2)], [F(1, 2), F(5, 4)]]
    S2 = [[2 * x for x in row] for row in S]
    p = (
        S,
        np.zeros((2,) * 4, dtype=object),
        np.zeros((2,) * 4, dtype=object),
        [1, F(1, 2)],
        [[(0, 1)], [(1, 0)]],
    )
    kw = {
        "complete": True,
        "causal_sufficiency": True,
        "stable_mechanism": True,
        "regime_covariances": [S2],
        "sixth": np.zeros((2,) * 6, dtype=object),
        "sixth_error": np.zeros((2,) * 6, dtype=object),
        "margin": F(1, 10),
    }
    w1, var1 = _residual_model(S, ((), (0,)))
    w2, var2 = _residual_model(S, ((1,), ()))
    assert (var1, var2) == ([F(1), F(1)], [F(4, 5), F(5, 4)])
    shifts = tuple(
        tuple(sum(a * b for a, b in zip(row, p[3], strict=True)) for row in w)
        for w in (w1, w2)
    )
    assert shifts == ((F(1), F(0)), (F(4, 5), F(1, 2)))
    out = identify(*p, **kw)
    assert out.statuses == ("positive", "undetermined")
    assert len(out.feasible_graphs) == 2
