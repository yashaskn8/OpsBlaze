"""Tie-invariant offline calibration and serialized model admission."""

from itertools import product
from fractions import Fraction

import pytest

from backend.evaluation.ml_quality import (
    apply_isotonic_calibration,
    fit_isotonic_calibration,
)


def _oracle(scores, labels):
    """Brute partitions over distinct knots; never calls PAVA."""
    xs = sorted(set(scores))
    groups = [[y for x2, y in zip(scores, labels, strict=True) if x2 == x] for x in xs]
    best = None
    for cuts in product((0, 1), repeat=len(xs) - 1):
        spans = []
        start = 0
        for index, cut in enumerate((*cuts, 1)):
            if cut:
                vals = [y for group in groups[start:index + 1] for y in group]
                spans.append((start, index + 1, Fraction(sum(vals), len(vals))))
                start = index + 1
        if any(a[2] > b[2] for a, b in zip(spans, spans[1:])):
            continue
        error = sum(
            (y - mean) ** 2
            for start, end, mean in spans for group in groups[start:end] for y in group
        )
        fitted = [mean for start, end, mean in spans for _ in range(start, end)]
        if best is None or error < best[0]:
            best = error, fitted
    return [float(x) for x in best[1]]


def test_tied_score_order_invariance_and_exact_partition():
    scores = [0, 0, 1, 1, 2, 2]
    for labels in product((0, 1), repeat=len(scores)):
        expected = _oracle(scores, labels)
        model = fit_isotonic_calibration(scores, labels)
        assert apply_isotonic_calibration([0, 1, 2], model) == expected
        reverse = fit_isotonic_calibration(scores[::-1], labels[::-1])
        assert apply_isotonic_calibration([0, 1, 2], reverse) == expected


@pytest.mark.parametrize("model", [
    {"thresholds": [1, 0], "values": [.1, .2]},
    {"thresholds": [0, 0], "values": [.1, .2]},
    {"thresholds": [float("nan")], "values": [.5]},
    {"thresholds": [0], "values": [float("nan")]},
    {"thresholds": [0, 1], "values": [.8, .2]},
    {"thresholds": [0], "values": [1.1]},
    {"thresholds": [0], "values": [True]},
])
def test_reject_malformed_isotonic_models(model):
    with pytest.raises(ValueError, match="invalid isotonic"):
        apply_isotonic_calibration([0], model)


def test_old_valid_step_format_and_extrapolation():
    model = {"thresholds": [0, 1], "values": [.2, .8]}
    assert apply_isotonic_calibration([-1, 0, .1, 1, 2], model) == [.2, .2, .8, .8, .8]
