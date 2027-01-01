"""Indefinite hybrid associations cannot certify conditional correlation."""
import math

import numpy as np
import pytest

from backend.investigator.topology_inference import (
    _analyze_normal_history,
    _fisher_z,
    _pcorr,
    infer_topology_hypotheses,
)


def test_actual_hybrid_history_declines_impossible_collider():
    rng = np.random.default_rng(79)
    a = rng.normal(size=(128, 2)) @ rng.normal(size=(2, 3))
    raw = a * rng.uniform(0.1, 3, size=3)
    x = np.column_stack([raw[:, 0], np.exp(np.clip(raw[:, 1], -5, 5)), np.tanh(raw[:, 2])])
    _, _, _, _, _, R, *_ = _analyze_normal_history(x)
    assert np.linalg.eigvalsh(R)[0] < -0.01
    assert math.isnan(_pcorr(R, 1, 2, (0,)))
    hyp = infer_topology_hypotheses(x, None, ())
    assert hyp.cpdag_directed == ()
    assert set(hyp.cpdag_undirected) == {(0, 1), (0, 2)}


def test_two_conditioners_cannot_cancel_invalid_intermediate_values():
    R = np.array([
        [1.0, -0.2310, -0.8321, -0.8156],
        [-0.2310, 1.0, -0.8932, 0.9170],
        [-0.8321, -0.8932, 1.0, -0.3253],
        [-0.8156, 0.9170, -0.3253, 1.0],
    ])
    assert math.isnan(_pcorr(R, 0, 1, (2, 3)))
    assert math.isnan(_pcorr(R, 0, 1, (3, 2)))


@pytest.mark.parametrize("r", [1.001, -1.001, float("inf"), -float("inf"), float("nan")])
def test_fisher_rejects_impossible_correlations(r):
    assert math.isnan(_fisher_z(r, 100, 1))


@pytest.mark.parametrize("sign", [-1, 1])
def test_roundoff_and_exact_unit_correlation_are_retained(sign):
    assert _fisher_z(sign * (1 + 1e-9), 100, 1) == _fisher_z(sign, 100, 1)
