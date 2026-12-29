"""Behavioural probes for sparse conditional changes. No corpus inputs."""

import numpy as np
import pytest

from scripts.genesis3_sparse import localize


def fixture():
    rng = np.random.default_rng(492)
    x = rng.normal(size=(640 + 40 * 48, 4))
    x[:, 1] += x[:, 0] ** 2
    x[:, 2] += 2 * x[:, 1]
    return x[:640], x[640:-48].reshape(39, 48, 4), x[-48:]


GRAPH = ((0, 1), (1, 2))


def test_nonlinear_propagation_and_quieter_independent_change():
    fit, cal, x = fixture()
    x[:, 0] += 2
    growth = x[:, 0] ** 2 - (x[:, 0] - 2) ** 2
    x[:, 1] += growth
    x[:, 2] += 2 * growth
    x[:, 3] *= 0.05
    result = localize(fit, cal, x, (GRAPH,))
    assert result.selected == (0, 3)
    assert result == localize(fit, cal[::-1], x, (GRAPH, GRAPH))


def test_one_extreme_point_is_not_a_persistent_intercept_or_spread_change():
    fit, cal, x = fixture()
    x[:, 2] -= 4 * x[:, 1]
    x[0, 3] = 10000
    assert localize(fit, cal, x, (GRAPH,)).selected == (2,)


def test_graph_order_and_units_preserve_disagreement():
    fit, cal, x = fixture()
    for block in (fit, cal, x):
        block[..., 3] += 20 * block[..., 0]
    x[:, 0] += 2
    x[:, 3] += 40
    left, right = (*GRAPH, (0, 3)), (*GRAPH, (3, 0))
    result = localize(fit, cal, x, (left, right))
    assert 0 in result.ambiguous and 3 in result.ambiguous
    assert result == localize(-fit, -cal, -x, (right, left))


def test_invalid_evidence_and_ties():
    fit, cal, x = fixture()
    for graphs in ((), (((1, 2), (2, 1)),), (((True, 1),),), (((0, 4),),)):
        with pytest.raises(ValueError):
            localize(fit, cal, x, graphs)
    for broken in (x[:3], x * np.inf, x.astype(bool)):
        with pytest.raises(ValueError):
            localize(fit, cal, broken, (GRAPH,))
    cal[:] = x
    assert localize(fit, cal, x, (GRAPH,)).tail_fractions == (1.0,) * 4
    fit[:, 2] = fit[:, 0]
    with pytest.raises(ValueError):
        localize(fit, cal, x, (((0, 1), (2, 1)),))
