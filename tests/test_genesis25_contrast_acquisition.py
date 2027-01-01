"""One scalar projection never masquerades as individual component evidence."""

from fractions import Fraction
from itertools import product

import numpy as np
import pytest

from scripts.genesis21_moment_scope import CalibratedMomentDeclaration
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis24_ambiguity_witness import find_witnesses
from scripts.genesis25_contrast_acquisition import (
    ContrastProbe,
    _bins,
    _projection,
    assess_contrast,
    choose_contrast,
    choose_contrast_grid,
)
from scripts.genesis21_moment_bounds import _matrix


def q(v):
    return Fraction.from_float(float(v))


def declaration():
    return CalibratedMomentDeclaration(
        ("direct", "shared"),
        "mock scalar calibration",
        "mock moment basis",
        True,
        True,
        True,
        True,
    )


def test_known_zero_projection_does_not_force_unknown_components_to_zero():
    S = np.eye(2)
    r = np.zeros(2)
    E = np.zeros((2, 2))
    e = np.ones(2)
    p = ContrastProbe("mix", "rhs_contrast", (0.5, 0.5), 0.0, 1, "calibrated")
    result = assess_contrast(S, r, E, e, p, 0.0)
    assert result.statuses == ("undetermined", "undetermined")
    assert all(lo <= -1.0 and hi >= 1.0 for lo, hi in result.intervals)
    assert not result.certified


@pytest.mark.parametrize("kind", ["rhs_contrast", "gram_variance"])
def test_actual_psd_perturbations_remain_inside_single_projection_posterior(kind):
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.array([0.2, 0.1])
    E = np.ones((2, 2)) * 0.05
    e = np.array([0.5, 0.15])
    p = ContrastProbe("mix", kind, (0.5, -0.5), 0.005, 1, "calibrated")
    z = [Fraction(1, 2), Fraction(-1, 2)]
    for sv, sr in product((-1.0, 0.0, 1.0), repeat=2):
        a = q(S[0, 0])
        b = q(S[0, 1]) + q(E[0, 1]) * q(sv)
        c = q(S[1, 1])
        u = q(r[0]) + q(e[0]) * q(sr)
        v = q(r[1])
        det = a * c - b * b
        assert a > 0 and det > 0
        beta = ((c * u - b * v) / det, (a * v - b * u) / det)
        projection = (
            z[0] * u + z[1] * v
            if kind == "rhs_contrast"
            else a * z[0] ** 2 + 2 * b * z[0] * z[1] + c * z[1] ** 2
        )
        observed = float(projection)
        out = assess_contrast(S, r, E, e, p, observed)
        assert not out.certified
        assert all(
            lo is not None and hi is not None and q(lo) <= value <= q(hi)
            for (lo, hi), value in zip(out.intervals, beta, strict=True)
        )


def test_projection_grid_exhaustive_over_all_calibrated_output_values():
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.array([0.2, 0.1])
    E = np.ones((2, 2)) * 0.01
    e = np.array([0.5, 0.15])
    p = ContrastProbe("pair", "rhs_contrast", (0.75, -0.25), 0.005, 1, "calibrated")
    sf, ef = _matrix(S), _matrix(E)
    rf, ff = list(map(q, r)), list(map(q, e))
    worlds = find_witnesses(S, r, E, e).ambiguous
    bins, separated = _bins(sf, rf, ef, ff, p, worlds)
    c, err = _projection(sf, rf, ef, ff, p)
    assert bins[0][0] == c - err - q(p.radius)
    assert bins[-1][1] == c + err + q(p.radius)
    assert all(x[1] == y[0] for x, y in zip(bins[:-1], bins[1:], strict=True))
    assert separated


def test_contradiction_unbounded_prior_and_unpermitted_measurements():
    S = np.eye(2)
    r = np.array([0.1, 0.2])
    E = np.zeros((2, 2))
    e = np.array([0.1, 0.1])
    probe = ContrastProbe("pair", "rhs_contrast", (0.5, -0.5), 0.01, 1, "calibrated")
    out = assess_contrast(S, r, E, e, probe, 2.0)
    assert out.intervals == ((None, None),) * 2
    assert out.statuses == ("undetermined", "undetermined")
    assert not out.certified
    with pytest.raises(ValueError):
        assess_contrast(
            S,
            r,
            E,
            e,
            ContrastProbe(
                "oversized", "rhs_contrast", (1.0, 1.0), 0.01, 1, "calibrated"
            ),
            0.0,
        )
    weakS = [[1.0, 0.998], [0.998, 1.0]]
    weakr = [1.0, 1.0]
    weakE = [[0.0, 0.0], [0.0, 0.01]]
    weake = [0.0, 0.03]
    prior = orthants(weakS, weakr, weakE, weake)
    result = assess_contrast(weakS, weakr, weakE, weake, probe, 0.0)
    assert result.intervals == prior.intervals
    assert not result.certified


def test_contrast_selector_uses_declared_single_scalar_menu_and_budget_only():
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.array([0.2, 0.1])
    E = np.ones((2, 2)) * 0.01
    e = np.array([0.5, 0.15])
    menu = [
        ContrastProbe("rhs0", "rhs_contrast", (1.0, 0.0), 0.01, 1, "calibrated"),
        ContrastProbe("pair", "rhs_contrast", (0.75, -0.25), 0.005, 1, "calibrated"),
        ContrastProbe("var", "gram_variance", (0.5, 0.5), 0.005, 1, "calibrated"),
        ContrastProbe(
            "too_expensive", "rhs_contrast", (1.0, 0.0), 0.0, 2, "calibrated"
        ),
        ContrastProbe(
            "invalid_shape", "rhs_contrast", (1.0, 1.0), 0.0, 1, "calibrated"
        ),
    ]
    for fn in (choose_contrast, choose_contrast_grid):
        result = fn(S, r, E, e, menu, declaration=declaration(), targets=(0,), budget=1)
        assert {p.identity for p in result.prospects} == {"rhs0", "pair", "var"}
        assert result.selected in {"rhs0", "pair", "var"}
        assert not result.certified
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
