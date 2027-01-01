"""An empirical PR curve must not award impossible within-tie ranking."""

from itertools import permutations

import numpy as np
from backend.investigator.predictive_engine import (
    _evaluate_regime_stream,
    _subset_pr_auc,
    _threshold_average_precision,
)


def _oracle(labels, scores):
    positive = sum(labels)
    if not positive:
        return None
    before = 0
    total = 0.0
    for threshold in sorted(set(scores), reverse=True):
        chosen = [y for y, p in zip(labels, scores, strict=True) if p >= threshold]
        tp = sum(chosen)
        total += (tp - before) / positive * tp / len(chosen)
        before = tp
    return total


def test_tie_order_does_not_change_average_precision():
    labels = [0, 1, 0, 1, 1, 0]
    scores = [0.2, 0.3, 0.3, 0.3, 0.2, 0.8]
    expected = _oracle(labels, scores)
    for order in permutations(range(len(labels))):
        y, p = np.array(labels)[list(order)], np.array(scores)[list(order)]
        assert np.isclose(_threshold_average_precision(y, p), expected)
        assert _subset_pr_auc(y, p) == round(expected, 4)
    assert _subset_pr_auc(np.array([0, 1]), np.array([0.5, 0.5])) == 0.5
    assert _subset_pr_auc(np.array([1, 0]), np.array([0.5, 0.5])) == 0.5
    assert _subset_pr_auc(np.zeros(3), np.ones(3)) is None
    assert _subset_pr_auc(np.ones(3), np.ones(3)) == 1.0


def test_unique_scores_match_previous_formula():
    rng = np.random.default_rng(98)
    for _ in range(50):
        p = rng.permutation(30) / 30
        y = rng.integers(0, 2, 30)
        ys = y[np.argsort(-p)]
        expected = float(np.sum(np.cumsum(ys) / np.arange(1, 31) * ys) / y.sum())
        assert np.isclose(_threshold_average_precision(y, p), expected)


def test_integrated_constant_persistence_scores_ap_equals_positive_rate():
    series = np.resize(np.array([0., 0., 0., 1., 0.]), 65)
    report = _evaluate_regime_stream(
        series[None, :], [0], 2, event_threshold=.5, eval_start=20,
        period_slots=288, step_minutes=5,
    )
    persistence = report["onset"]["persistence"]
    assert persistence["pr_auc"] == round(persistence["positives"] / persistence["n"], 4)
