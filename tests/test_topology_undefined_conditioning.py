import math

import numpy as np
import pytest

from backend.investigator.topology_inference import (
    _fisher_z,
    _pcorr,
    infer_topology_hypotheses,
)


def sample(seed=8):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=320)
    y = 0.9 * x + rng.normal(scale=0.25, size=len(x))
    return np.column_stack([x, x, y, rng.normal(size=len(x))])


@pytest.mark.parametrize("seed", [8, 31, 77])
def test_production_alias_no_false_independence_pruning(seed):
    x = sample(seed)
    R = np.corrcoef(x, rowvar=False)
    assert math.isnan(_pcorr(R, 0, 2, (1,)))
    assert math.isnan(_fisher_z(_pcorr(R, 0, 2, (1,)), len(x), 1))
    out = infer_topology_hypotheses(x, None, [])
    # No assertion of which duplicate gauge owns the relationship: preserve
    # entire ambiguous class without certifying a direct causal arrow.
    assert set(out.cpdag_undirected) == {(0, 1), (0, 2), (1, 2)}
    assert not out.cpdag_directed


def independent_residual_corr(a, i, j, cond):
    c = np.column_stack([np.ones(len(a)), a[:, list(cond)]])
    residual = []
    for target in (i, j):
        residual.append(
            a[:, target] - c @ np.linalg.lstsq(c, a[:, target], rcond=None)[0]
        )
    if min(np.linalg.norm(x) for x in residual) < 1e-9:
        return np.nan
    return float(np.corrcoef(residual)[0, 1])


def test_redundant_conditioners_with_positive_residual_span_still_estimable():
    rng = np.random.default_rng(7)
    c = rng.normal(size=200)
    x = rng.normal(size=200)
    y = 0.7 * x + 0.8 * c + rng.normal(size=200)
    a = np.column_stack([x, y, c, c])
    expected = independent_residual_corr(a, 0, 1, (2, 3))
    assert np.isclose(
        _pcorr(np.corrcoef(a, rowvar=False), 0, 1, (2, 3)), expected, atol=1e-12
    )
    more = np.column_stack([a, c])
    assert np.isclose(
        _pcorr(np.corrcoef(more, rowvar=False), 0, 1, (2, 3, 4)), expected, atol=1e-12
    )


def test_ordinary_conditional_zero_is_still_valid_independence():
    R = np.array([[1.0, 0.25, 0.5], [0.25, 1.0, 0.5], [0.5, 0.5, 1.0]])
    result = _pcorr(R, 0, 1, (2,))
    assert result == 0.0 and _fisher_z(result, 100, 1) == 0.0


def test_exact_residual_dependence_after_nonalias_control_is_not_discarded():
    rng = np.random.default_rng(14)
    c = rng.normal(size=200)
    x = rng.normal(size=200)
    data = np.column_stack([c + x, 2 * c - 3 * x, c])
    result = _pcorr(np.corrcoef(data, rowvar=False), 0, 1, (2,))
    assert np.isclose(result, -1.0, atol=1e-12)


def test_ordinary_nondegenerate_conditioning_retains_reference_precision():
    rng = np.random.default_rng(145)
    for _ in range(12):
        a = rng.normal(size=(180, 6))
        a[:, 1] += 0.3 * a[:, 0]
        R = np.corrcoef(a, rowvar=False)
        for cond in ((2,), (2, 3)):
            expected = independent_residual_corr(a, 0, 1, cond)
            assert np.isclose(_pcorr(R, 0, 1, cond), expected, atol=1e-12)
        # Full rank k>=3 preserves established regularized result.
        sub = R[np.ix_((0, 1, 2, 3, 4), (0, 1, 2, 3, 4))]
        P = np.linalg.inv(sub + np.eye(len(sub)) * 1e-6)
        assert _pcorr(R, 0, 1, (2, 3, 4)) == float(
            -P[0, 1] / math.sqrt(P[0, 0] * P[1, 1])
        )
