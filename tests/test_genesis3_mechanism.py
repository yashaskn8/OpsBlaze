"""Controlled falsification tests. No corpus labels or estimated field accuracy."""

import numpy as np
import pytest

from scripts.genesis3_mechanism import localize


def observations():
    rng = np.random.default_rng(73)
    data = rng.normal(size=(512 + 41 * 24, 4))
    data[:, 1] += 3 * data[:, 0]
    data[:, 2] += data[:, 1]
    return data[:512], data[512:-24].reshape(40, 24, 4), data[-24:]


CHAIN = ((0, 1), (1, 2))


def test_parallel_changes_do_not_multiply_into_propagated_roots():
    fit, cal, x = observations()
    x += [3, 9, 9, -4]
    result = localize(fit, cal, x, (CHAIN,))
    assert result.selected == (0, 3)
    assert not result.ambiguous
    assert result.selected == localize(fit, cal[::-1], x, (CHAIN, CHAIN)).selected


def test_different_plausible_directions_do_not_get_decided_by_graph_order():
    fit, cal, x = observations()
    # Near-collinear measurements give both directions similar predictive
    # support. Change the physical coupling in all phases together.
    for a in (fit, cal, x):
        a[..., 1:3] += 7 * a[..., :1]
    x += [3, 30, 30, -4]
    reverse = ((1, 0), (1, 2))
    result = localize(fit, cal, x, (CHAIN, reverse))
    assert result == localize(fit, cal, x, (reverse, CHAIN))
    assert result.selected == (3,)
    assert set(result.ambiguous) == {0, 1}


def test_graph_disagreement_is_node_specific():
    fit, cal, x = observations()
    x += [3, 9, 9, -4]
    result = localize(fit, cal, x, (CHAIN, ((1, 0), (1, 2))))
    assert result.selected == (0, 3)
    assert result.ambiguous == (1,)


def test_conditional_sign_change_is_visible_even_when_marginal_means_are_stable():
    fit, cal, x = observations()
    x[:, 0] -= x[:, 0].mean()
    x[:, 1] = -3 * x[:, 0]
    x[:, 2] = x[:, 1]
    assert localize(fit, cal, x, (CHAIN,)).selected == (1,)


def test_scale_offset_and_relabeling_preserve_decisions():
    fit, cal, x = observations()
    x += [3, 9, 9, -4]

    def change(a):
        return a[..., ::-1] * [-8, .01, 1, 35] + [20, 8, 0, 1]

    out = localize(change(fit), change(cal), change(x), (((3, 2), (2, 1)),))
    assert out.selected == (0, 3)
    assert not out.ambiguous


@pytest.mark.parametrize("graphs", [
    (), (((0, 1), (1, 0)),), (((1, 1),),), (((True, 2),),), (((4, 0),),),
])
def test_unusable_graphs_rejected(graphs):
    with pytest.raises(ValueError):
        localize(*observations(), graphs)


def test_missing_values_insufficient_calibration_and_unidentified_parent_model():
    fit, cal, x = observations()
    for malformed in (x[:2], x * np.nan, x.astype(bool), x * 1e90):
        with pytest.raises(ValueError):
            localize(fit, cal, malformed, (CHAIN,))
    with pytest.raises(ValueError):
        localize(fit, cal[:18], x, (CHAIN,))
    fit[:, 1] = fit[:, 0]
    with pytest.raises(ValueError):
        localize(fit, cal, x, (((0, 2), (1, 2)),))


def test_ties_count_against_discovery_and_no_recovery_is_exposed():
    fit, cal, x = observations()
    x += [4, 12, 12, 0]
    cal[:] = x
    result = localize(fit, cal, x, (CHAIN,))
    assert result.selected == result.ambiguous == ()
    assert result.tail_fractions == (1.,) * 4
