"""Exact population moment conditional graph constraints, not raw telemetry proofs."""

from dataclasses import replace
from fractions import Fraction
from itertools import product
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from scripts.genesis29_residual_cumulants import covariance_only, identify, marginal
from scripts.genesis29_residual_moment_scope import (
    DeclaredResidualMomentModel,
    scoped_identify,
)


def two_node():
    M = np.array([[1.0, 0.0], [0.5, 1.0]])
    cov = M @ M.T
    K = np.einsum("s,is,js,ks,ls->ijkl", [3.0, 4.0], M, M, M, M)
    return cov, K, [((0, 1),), ((1, 0),)]


def test_shared_tensor_constraints_eliminate_reverse_that_all_marginals_allow():
    cov, K, graphs = two_node()
    E = np.ones_like(K)
    kw = {"complete": True, "causal_sufficiency": True}
    base = covariance_only(cov, K, E, [1.0, 0.5], graphs, **kw)
    row = marginal(cov, K, E, [1.0, 0.5], graphs, **kw)
    full = identify(cov, K, E, [1.0, 0.5], graphs, **kw)
    assert len(base.feasible_graphs) == len(row.feasible_graphs) == 2
    assert base.statuses == row.statuses == ("positive", "undetermined")
    assert full.feasible_graphs == (((0, 1),),)
    assert full.rejected_joint_fourth == 1
    assert full.statuses == ("positive", "within_margin")
    assert full.complete_support
    assert not full.certified


def test_exact_gaussian_observational_equivalence_remains_unresolved():
    cov, K, graphs = two_node()
    K = np.zeros_like(K)
    out = identify(
        cov, K, K, [1.0, 0.5], graphs, complete=True, causal_sufficiency=True
    )
    assert len(out.feasible_graphs) == 2
    assert out.statuses == ("positive", "undetermined")
    assert not out.complete_support
    assert not out.certified


def test_rational_population_covariance_and_cumulants_are_not_rounded():
    M = [[Fraction(1), Fraction(0)], [Fraction(1, 3), Fraction(1)]]
    cov = [
        [str(sum(M[i][s] * M[j][s] for s in range(2))) for j in range(2)]
        for i in range(2)
    ]
    K = np.empty((2,) * 4, dtype=object)
    for i, j, k, l in product(range(2), repeat=4):
        K[i, j, k, l] = str(
            sum(
                Fraction(3 + s) * M[i][s] * M[j][s] * M[k][s] * M[l][s]
                for s in range(2)
            )
        )
    result = identify(
        cov,
        K,
        np.zeros((2,) * 4),
        ["1", "1/3"],
        [[(0, 1)], [(1, 0)]],
        complete=True,
        causal_sufficiency=True,
    )
    assert result.covariance_feasible == 2
    assert result.feasible_graphs == (((0, 1),),)
    assert result.statuses == ("positive", "within_margin")
    assert not result.certified


def test_incomplete_or_hidden_scope_cannot_prune_or_certify():
    cov, K, graphs = two_node()
    for complete, sufficient in [(False, True), (True, False), (False, False)]:
        out = identify(
            cov,
            K,
            np.zeros_like(K),
            [1.0, 0.5],
            graphs,
            complete=complete,
            causal_sufficiency=sufficient,
        )
        assert len(out.feasible_graphs) == 2
        assert out.statuses == ("undetermined", "undetermined")
        assert out.disposition == "unresolved_declared_model"
        assert not out.certified


def test_inconsistent_symmetric_tensor_or_invalid_covariance_withholds():
    cov, K, graphs = two_node()
    corrupt = K.copy()
    corrupt[0, 0, 0, 1] += 1.0
    out = identify(
        cov,
        corrupt,
        np.zeros_like(K),
        [1.0, 0.5],
        graphs,
        complete=True,
        causal_sufficiency=True,
    )
    assert out.disposition == "inconsistent_symmetric_tensor_budget"
    assert out.statuses == ("undetermined", "undetermined")
    invalid = identify(
        [[1.0, 2.0], [2.0, 1.0]],
        K,
        np.zeros_like(K),
        [1.0, 0.5],
        graphs,
        complete=True,
        causal_sufficiency=True,
    )
    assert invalid.disposition == "invalid_exact_covariance"
    assert invalid.statuses == ("undetermined", "undetermined")
    with pytest.raises(ValueError):
        identify(
            cov,
            K,
            np.zeros_like(K),
            [1.0, 0.5],
            [[(0, 1), (1, 0)]],
            complete=True,
            causal_sufficiency=True,
        )


def test_bounded_shift_uncertainty_does_not_assert_exact_absence():
    cov, K, graphs = two_node()
    e = np.zeros_like(K)
    out = identify(
        cov,
        K,
        e,
        [1.0, 0.5],
        graphs,
        complete=True,
        causal_sufficiency=True,
        shift_error=[0.0, 0.2],
    )
    assert out.feasible_graphs == (((0, 1),),)
    assert out.statuses == ("positive", "undetermined")
    assert not out.certified


def test_numerical_infeasible_status_without_exact_witness_cannot_exclude_true_graph():
    cov, K, graphs = two_node()
    with patch(
        "scripts.genesis29_residual_cumulants.linprog",
        return_value=SimpleNamespace(status=2, success=False),
    ):
        out = identify(
            cov,
            K,
            np.ones_like(K),
            [1.0, 0.5],
            graphs,
            complete=True,
            causal_sufficiency=True,
        )
    assert ((0, 1),) in out.feasible_graphs
    assert not out.certified


def test_scope_wrapper_requires_exact_covariance_and_independent_external_model_declarations():
    cov, K, graphs = two_node()
    d = DeclaredResidualMomentModel(
        "mock exact covariance",
        "mock tensor budget",
        "mock shift budget",
        "mock linear SEM",
        "mock independent noise",
        "mock exhaustive family",
        "mock fully observed scope",
        True,
        True,
        True,
        True,
        True,
    )
    for invalid in (
        None,
        replace(d, exact_population_covariance_reference=""),
        replace(d, exact_covariance_justified=False),
        replace(d, no_unobserved_common_causes_justified=False),
        replace(d, complete_linear_independent_error_family_justified=False),
    ):
        result = scoped_identify(
            cov, K, np.zeros_like(K), [1.0, 0.5], graphs, declaration=invalid
        )
        assert result.statuses == ("undetermined", "undetermined")
        assert not result.certified
    result = scoped_identify(
        cov, K, np.zeros_like(K), [1.0, 0.5], graphs, declaration=d
    )
    assert result.complete_support
    assert result.certified is False
