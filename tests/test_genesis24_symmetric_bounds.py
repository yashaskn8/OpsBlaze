"""Rational oracle for coupled-row moment uncertainty; no causal certification."""

from fractions import Fraction
from itertools import product

import numpy as np

from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis24_symmetric_bounds import _cut, _upper_abs, identify


def q(v):
    return Fraction.from_float(float(v))


def test_exact_symmetric_corners_and_interiors_remain_inside_tightened_enclosure():
    S = np.array([[1.8, 0.65], [0.65, 1.25]])
    r = np.array([0.8, 0.65])
    E = np.array([[0.02, 0.13], [0.13, 0.02]])
    e = np.array([0.015, 0.015])
    old = orthants(S, r, E, e, margin=0.1)
    out = identify(S, r, E, e, margin=0.1)
    assert out.certified is False
    for (a, b), (c, d) in zip(old.intervals, out.intervals, strict=True):
        assert a <= c <= d <= b
    for signs in product((-1.0, 0.0, 1.0), repeat=5):
        a = q(S[0, 0]) + q(E[0, 0]) * q(signs[0])
        b = q(S[0, 1]) + q(E[0, 1]) * q(signs[1])
        c = q(S[1, 1]) + q(E[1, 1]) * q(signs[2])
        v = q(r[0]) + q(e[0]) * q(signs[3])
        w = q(r[1]) + q(e[1]) * q(signs[4])
        det = a * c - b * b
        for (lo, hi), z in zip(
            out.intervals, ((c * v - b * w) / det, (a * w - b * v) / det), strict=True
        ):
            assert q(lo) <= z <= q(hi)


def test_rational_absolute_value_chord_majorizes_all_exact_points_at_boundary_and_middle():
    line = [Fraction(2), Fraction(-3)]
    box = ((Fraction(1), Fraction(4)), (Fraction(1), Fraction(3)))
    slope, offset = _upper_abs(line, box, (1, 1))
    for a in [Fraction(1), Fraction(5, 2), Fraction(4)]:
        for b in [Fraction(1), Fraction(2), Fraction(3)]:
            actual = abs(line[0] * a + line[1] * b)
            assert actual <= slope[0] * a + slope[1] * b + offset


def test_coupled_observation_fixture_validates_derived_support_inequalities_directly():
    rng = np.random.default_rng(729)
    n = 4
    for _ in range(40):
        S = np.eye(n) * 3 + np.ones((n, n)) / 4
        E = np.ones((n, n)) * 0.07
        e = np.ones(n) * 0.02
        d = rng.uniform(-0.99, 0.99, (n, n)) * E
        d = (d + d.T) / 2
        beta = rng.uniform(-1, 1, n)
        v = rng.uniform(-0.99, 0.99, n) * e
        r = (S + d) @ beta - v
        sign = np.where(beta >= 0, 1, -1)
        box = tuple((q(b - 0.1), q(b + 0.1)) for b in beta)
        # Orthant-box condition is essential for the sign-linearization.
        box = tuple(
            (max(lo, Fraction()), hi) if s > 0 else (lo, min(hi, Fraction()))
            for (lo, hi), s in zip(box, sign, strict=True)
        )
        z = list(map(q, rng.uniform(-1, 1, n)))
        A, b = _cut(
            [[q(x) for x in rr] for rr in S],
            list(map(q, r)),
            [[q(x) for x in rr] for rr in E],
            list(map(q, e)),
            box,
            sign,
            z,
        )
        # There is positive slack in generated budgets; rational verification
        # below is exact on all submitted float bytes.
        for row, upper in zip(A, b, strict=True):
            assert sum(v * q(w) for v, w in zip(row, beta, strict=True)) <= upper


def test_weak_information_stays_unresolved_without_independently_justified_structure():
    out = identify(
        [[1.0, 0.998], [0.998, 1.0]],
        [1.0, 1.0],
        [[0.0, 0.0], [0.0, 0.01]],
        [0.0, 0.03],
        margin=0.1,
    )
    assert out.statuses == ("undetermined", "undetermined")
    assert out.certified is False
    constrained = identify(
        [[1.0, 0.998], [0.998, 1.0]],
        [1.0, 1.0],
        [[0.0, 0.0], [0.0, 0.01]],
        [0.0, 0.03],
        constraints=(np.vstack([np.eye(2), -np.eye(2)]), np.ones(4) * 2.0),
    )
    assert all(
        lo <= 0.5 <= hi and lo >= -2.000001 and hi <= 2.000001
        for lo, hi in constrained.intervals
    )


def test_contradictory_structural_constraints_cannot_manufacture_certainty():
    out = identify(
        np.eye(2),
        [0.2, 0.3],
        np.zeros((2, 2)),
        np.zeros(2),
        constraints=(np.array([[1.0, 0.0], [-1.0, 0.0]]), [0.0, -1.0]),
    )
    assert out.intervals == ((None, None),) * 2
    assert out.statuses == ("undetermined", "undetermined")
    assert out.certified is False
