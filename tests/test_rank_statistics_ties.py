"""Benign rank-evidence integrity; independent pair-count oracle (no SciPy runtime)."""

import warnings

import numpy as np
import pytest
from backend.investigator.rank_statistics import (
    average_rank_correlation,
    average_ranks_1d,
)
from backend.investigator.topology_inference import (
    _analyze_normal_history,
    infer_topology_hypotheses,
)


def oracle_rank(x):
    return np.array(
        [np.count_nonzero(x < v) + (np.count_nonzero(x == v) - 1) * 0.5 for v in x]
    )


def oracle_corr(x):
    rank = np.column_stack([oracle_rank(x[:, i]) for i in range(x.shape[1])])
    with np.errstate(invalid="ignore", divide="ignore"):
        r = np.nan_to_num(np.corrcoef(rank, rowvar=False), nan=0.0)
    np.fill_diagonal(r, 1.0)
    return r


def test_exact_average_ties_independent_rank_counts_and_nonfinite():
    rng = np.random.default_rng(12)
    for n in (12, 19, 72):
        for _ in range(12):
            x = rng.integers(-3, 4, size=n)
            np.testing.assert_array_equal(average_ranks_1d(x), oracle_rank(x))
            np.testing.assert_array_equal(
                average_ranks_1d(x[::-1]), oracle_rank(x[::-1])
            )
    with pytest.raises(ValueError):
        average_ranks_1d(np.array([1.0, np.nan]))
    with pytest.raises(ValueError):
        average_rank_correlation(np.ones((1, 2)))


def test_independently_quantized_correlation_matches_oracle_and_permutation():
    rng = np.random.default_rng(69)
    values = np.column_stack(
        [rng.integers(0, 3, 80), rng.integers(0, 4, 80), np.full(80, 7)]
    )
    expected = oracle_corr(values)
    np.testing.assert_allclose(average_rank_correlation(values), expected, atol=1e-15)
    np.testing.assert_allclose(
        average_rank_correlation(values[rng.permutation(len(values))]),
        expected,
        atol=1e-15,
    )


def test_real_normal_history_constant_false_edges_removed():
    mixed = np.column_stack(
        [np.ones(128), np.ones(128) * 2, np.random.default_rng(1).normal(size=(128, 2))]
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        R = _analyze_normal_history(mixed)[5]
        result = infer_topology_hypotheses(mixed, None, [])
    np.testing.assert_array_equal(R[:2, :], np.eye(4)[:2, :])
    assert not any(0 in edge or 1 in edge for edge in result.selected_edges)


def test_tied_monotonic_relationship_retains_positive_and_negative_signal():
    x = np.repeat(np.arange(8), 7)
    data = np.column_stack([x, x * 2 + 10, -x])
    r = average_rank_correlation(data)
    np.testing.assert_allclose(r, [[1, 1, -1], [1, 1, -1], [-1, -1, 1]], atol=1e-15)


def test_untied_order_and_correlation_unmodified():
    rng = np.random.default_rng(152)
    data = rng.uniform(-1, 1, size=(100, 5))
    ranks = np.empty_like(data)
    for j in range(data.shape[1]):
        order = np.argsort(data[:, j], kind="mergesort")
        ranks[order, j] = np.arange(len(data))
    expected = np.corrcoef(ranks, rowvar=False)
    np.fill_diagonal(expected, 1.0)  # identical to incumbent output
    np.testing.assert_array_equal(average_rank_correlation(data), expected)
