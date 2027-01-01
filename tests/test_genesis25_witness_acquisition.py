"""Actual calibrated-observation intersections, robust outcome coverage and abstention."""

from fractions import Fraction
from itertools import product

import numpy as np
import pytest

from scripts.genesis21_moment_scope import CalibratedMomentDeclaration
from scripts.genesis24_ambiguity_witness import find_witnesses
from scripts.genesis25_witness_acquisition import (
    Measurement,
    _bins,
    _moment,
    _update,
    apply_measurement,
    assess_measurement,
    choose,
    choose_grid,
)


def q(v):
    return Fraction.from_float(float(v))


def declaration():
    return CalibratedMomentDeclaration(
        ("direct", "shared"),
        "controlled calibration",
        "controlled moments",
        True,
        True,
        True,
        True,
    )


def test_exact_intersection_covers_actual_closed_measurement_interval():
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.array([0.2, 0.1])
    E = np.array([[0.05, 0.08], [0.08, 0.05]])
    e = np.array([0.5, 0.2])
    p = Measurement("g", "gram", 0, 1, 0.02, 1, "declared reference")
    for value in (0.18, 0.23, 0.25, 0.33):
        out = apply_measurement(S, r, E, e, p, value)
        if out.gram is None:
            continue
        lo = max(q(S[0, 1]) - q(E[0, 1]), q(value) - q(p.radius))
        hi = min(q(S[0, 1]) + q(E[0, 1]), q(value) + q(p.radius))
        assert (
            q(out.gram[0, 1]) - q(out.gram_error[0, 1])
            <= lo
            <= hi
            <= q(out.gram[0, 1]) + q(out.gram_error[0, 1])
        )
        np.testing.assert_array_equal(out.gram, out.gram.T)
        np.testing.assert_array_equal(out.gram_error, out.gram_error.T)
        np.testing.assert_array_equal(out.rhs, r)
        assert out.certified is False


def test_invalid_or_inconsistent_new_observation_withholds_all_claims():
    S = np.eye(2)
    r = np.array([0.1, 0.2])
    E = np.ones((2, 2)) * 0.01
    e = np.ones(2) * 0.02
    p = Measurement("r", "rhs", 0, None, 0.01, 1, "declared reference")
    out = apply_measurement(S, r, E, e, p, 1.5)
    assert out.disposition == "inconsistent_measurement"
    assert out.gram is None
    b = assess_measurement(S, r, E, e, p, 1.5)
    assert b.intervals == ((None, None),) * 2
    assert b.statuses == ("undetermined", "undetermined")
    assert not b.certified
    assert apply_measurement(S, r, E, e, p, float("nan")).gram is None


def test_witness_refinement_covers_every_possible_measurement_outcome():
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.array([0.2, 0.1])
    E = np.ones((2, 2)) * 0.01
    e = np.array([0.5, 0.15])
    p = Measurement("rhs0", "rhs", 0, None, 0.01, 1, "declared reference")
    witness = find_witnesses(S, r, E, e).ambiguous
    grid, separation = _bins(S, r, E, e, p, witness)
    c, err = _moment(S, r, E, e, p)
    radius = q(p.radius)
    assert grid[0][0] == c - err - radius
    assert grid[-1][-1] == c + err + radius
    assert all(a[1] == b[0] for a, b in zip(grid[:-1], grid[1:], strict=True))
    assert separation >= 1
    assert len(grid) <= 12
    for lower, upper in grid:
        mid = (lower + upper) / 2
        outer = _update(S, r, E, e, p, lower, upper)
        actual = _update(S, r, E, e, p, mid, mid)
        if actual.rhs is None:
            continue
        assert outer.rhs is not None
        lo = max(c - err, mid - radius)
        hi = min(c + err, mid + radius)
        assert (
            q(outer.rhs[0]) - q(outer.rhs_error[0])
            <= lo
            <= hi
            <= q(outer.rhs[0]) + q(outer.rhs_error[0])
        )


def test_both_planners_obey_equal_cost_scope_and_only_measuring_real_response_decides():
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.array([0.2, 0.1])
    E = np.ones((2, 2)) * 0.01
    e = np.array([0.5, 0.15])
    menu = [
        Measurement("rhs0", "rhs", 0, None, 0.01, 1, "calibrated"),
        Measurement("rhs1", "rhs", 1, None, 0.01, 1, "calibrated"),
        Measurement("cov", "gram", 0, 1, 0.001, 1, "calibrated"),
        Measurement("expensive", "rhs", 0, None, 0.0, 2, "calibrated"),
        Measurement("unverified", "rhs", 0, None, 0.0, 1, ""),
    ]
    for fn in (choose, choose_grid):
        plan = fn(S, r, E, e, menu, declaration=declaration(), targets=(0,), budget=1)
        assert plan.selected == "rhs0"
        assert {p.identity for p in plan.prospects} == {"rhs0", "rhs1", "cov"}
        assert plan.certified is False
        assert (
            fn(S, r, E, e, menu, declaration=None, targets=(0,), budget=1).selected
            is None
        )
        assert (
            fn(
                S, r, E, e, menu, declaration=declaration(), targets=(0,), budget=0
            ).selected
            is None
        )
        with pytest.raises(ValueError):
            fn(S, r, E, e, menu, declaration=declaration(), targets=(0,), budget=True)
    # Same selected physical channel, two possible actual measurements.
    positive = assess_measurement(S, r, E, e, menu[0], 0.4)
    negative = assess_measurement(S, r, E, e, menu[0], -0.2)
    assert positive.statuses[0] == "positive"
    assert negative.statuses[0] == "negative"
    assert not positive.certified and not negative.certified


def test_actual_exact_psd_perturbations_remain_possible_after_selected_observation():
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.array([0.2, 0.1])
    E = np.ones((2, 2)) * 0.05
    e = np.array([0.5, 0.15])
    p = Measurement("g", "gram", 0, 1, 0.005, 1, "calibrated")
    for sd, sv in product((-1.0, 0.0, 1.0), repeat=2):
        a = q(S[0, 0])
        b = q(S[0, 1]) + q(E[0, 1]) * q(sd)
        c = q(S[1, 1])
        u = q(r[0]) + q(e[0]) * q(sv)
        v = q(r[1])
        det = a * c - b * b
        truth = ((c * u - b * v) / det, (a * v - b * u) / det)
        observation = float(b)
        out = assess_measurement(S, r, E, e, p, observation)
        assert all(
            lo is not None and hi is not None and q(lo) <= value <= q(hi)
            for (lo, hi), value in zip(out.intervals, truth, strict=True)
        )
        assert out.certified is False
