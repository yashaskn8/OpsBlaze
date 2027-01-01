"""Exact joint-variable containment and same-information regression."""

from fractions import Fraction
from itertools import product
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis24_joint_moment_bounds import _directions, _layout, _relax, identify


def q(v):
    return Fraction.from_float(float(v))


def test_every_joint_constraint_contains_exact_shared_product_witness():
    n = 3
    G = [
        [Fraction(2 if i == j else 1, 1 if i == j else 8) for j in range(n)]
        for i in range(n)
    ]
    D = [
        [Fraction(1, 32) if i == j else Fraction(-1, 32) for j in range(n)]
        for i in range(n)
    ]
    S = [[G[i][j] - D[i][j] for j in range(n)] for i in range(n)]
    E = [[Fraction(1, 16) for _ in range(n)] for _ in range(n)]
    beta = [Fraction(3, 4), Fraction(-1, 4), Fraction(1, 2)]
    residual = [Fraction(1, 64)] * n
    e = [Fraction(1, 32)] * n
    r = [
        sum((v * w for v, w in zip(row, beta, strict=True)), start=Fraction()) - offset
        for row, offset in zip(G, residual, strict=True)
    ]
    box = tuple((v - Fraction(1, 8), v + Fraction(1, 8)) for v in beta)
    A, b, bounds = _relax(S, r, E, e, box, None, list(_directions(S)))
    _, dvars, products = _layout(E, box)
    point = [Fraction()] * len(bounds)
    point[:n] = beta
    for (i, j), k in dvars.items():
        point[k] = D[i][j]
    for (i, j), k in products.items():
        point[k] = D[i][j] * beta[j]
    assert all(lo <= x <= hi for (lo, hi), x in zip(bounds, point, strict=True))
    assert all(
        sum((v * w for v, w in zip(row, point, strict=True)), start=Fraction()) <= upper
        for row, upper in zip(A, b, strict=True)
    )


def test_exact_psd_symmetric_perturbation_oracle_and_no_bound_widening():
    S = np.array([[1.8, 0.65], [0.65, 1.25]])
    r = np.array([0.8, 0.65])
    E = np.array([[0.02, 0.13], [0.13, 0.02]])
    e = np.array([0.015, 0.015])
    base = orthants(S, r, E, e, margin=0.1)
    out = identify(S, r, E, e, margin=0.1)
    assert not out.certified
    for (lo, hi), (a, b) in zip(base.intervals, out.intervals, strict=True):
        assert lo <= a <= b <= hi
    for signs in product((-1.0, 0.0, 1.0), repeat=5):
        a = q(S[0, 0]) + q(E[0, 0]) * q(signs[0])
        b = q(S[0, 1]) + q(E[0, 1]) * q(signs[1])
        c = q(S[1, 1]) + q(E[1, 1]) * q(signs[2])
        v = q(r[0]) + q(e[0]) * q(signs[3])
        w = q(r[1]) + q(e[1]) * q(signs[4])
        det = a * c - b * b
        assert a > 0 and det > 0
        for (lo, hi), z in zip(
            out.intervals, ((c * v - b * w) / det, (a * w - b * v) / det), strict=True
        ):
            assert q(lo) <= z <= q(hi)


def test_corrupted_lp_proposals_do_not_exclude_feasible_coefficients():
    S = np.array([[1.8, 0.65], [0.65, 1.25]])
    r = np.array([0.8, 0.65])
    E = np.array([[0.02, 0.13], [0.13, 0.02]])
    e = np.array([0.015, 0.015])

    def fake(*args, **kwargs):
        del args
        return SimpleNamespace(
            status=0,
            success=True,
            ineqlin=SimpleNamespace(marginals=np.full(len(kwargs["A_ub"]), -900.0)),
        )

    with patch("scripts.genesis24_joint_moment_bounds.linprog", side_effect=fake):
        out = identify(S, r, E, e)
    assert all(
        lo <= v <= hi
        for (lo, hi), v in zip(out.intervals, np.linalg.solve(S, r), strict=True)
    )
    assert out.certified is False


def test_unbounded_weak_proxy_is_not_artificially_constrained():
    S = [[1.0, 0.998], [0.998, 1.0]]
    r = [1.0, 1.0]
    E = [[0.0, 0.0], [0.0, 0.01]]
    e = [0.0, 0.03]
    old = orthants(S, r, E, e)
    out = identify(S, r, E, e)
    assert out == old
    assert out.intervals == ((None, None),) * 2
    assert not out.certified


def test_inconsistent_declared_structural_region_does_not_imply_certainty():
    out = identify(
        np.eye(2),
        [0.2, 0.3],
        np.zeros((2, 2)),
        np.zeros(2),
        constraints=(np.array([[1.0, 0.0], [-1.0, 0.0]]), [0.0, -1.0]),
    )
    assert out.statuses == ("undetermined", "undetermined")
    assert out.intervals == ((None, None),) * 2
    assert not out.certified
