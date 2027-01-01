"""Independent exact replay of explicit conditional ambiguity certificates."""

from fractions import Fraction

import numpy as np

from scripts.genesis24_ambiguity_witness import find_witnesses


def q(v):
    return Fraction.from_float(float(v))


def test_two_opposed_exact_feasible_worlds_under_same_moment_budget():
    S = [[1.0, 0.25], [0.25, 1.0]]
    r = [0.0, 0.0]
    E = [[0.0, 0.0], [0.0, 0.0]]
    e = [0.8, 0.3]
    out = find_witnesses(S, r, E, e, margin=0.1)
    assert out.certified is False
    assert {w.coordinate for w in out.ambiguous} == {0, 1}
    for witness in out.ambiguous:
        assert (
            witness.lower_world.practical_class != witness.higher_world.practical_class
        )
        for world in (witness.lower_world, witness.higher_world):
            D = [[Fraction(x) for x in row] for row in world.gram_perturbation]
            v = list(map(Fraction, world.rhs_perturbation))
            beta = list(map(Fraction, world.coefficients))
            assert all(
                abs(D[i][j]) <= q(E[i][j]) and D[i][j] == D[j][i]
                for i in range(2)
                for j in range(2)
            )
            assert all(abs(a) <= q(b) for a, b in zip(v, e, strict=True))
            G = [[q(S[i][j]) + D[i][j] for j in range(2)] for i in range(2)]
            assert G[0][0] > 0 and G[0][0] * G[1][1] - G[0][1] ** 2 > 0
            assert all(
                sum(a * b for a, b in zip(row, beta, strict=True)) == q(c) + d
                for row, c, d in zip(G, r, v, strict=True)
            )
            actual = (
                "positive"
                if beta[witness.coordinate] > q(0.1)
                else "negative"
                if beta[witness.coordinate] < -q(0.1)
                else "within_margin"
            )
            assert actual == world.practical_class


def test_absence_of_a_found_witness_does_not_certify_a_coefficient():
    result = find_witnesses(
        np.eye(2), [0.8, 0.7], np.zeros((2, 2)), np.zeros(2), margin=0.1
    )
    assert not result.ambiguous
    assert result.certified is False
    inconsistent = find_witnesses(
        np.eye(2),
        [0.0, 0.0],
        np.zeros((2, 2)),
        [0.4, 0.4],
        constraints=(np.array([[1.0, 0.0], [-1.0, 0.0]]), [-1.0, -1.0]),
    )
    assert not inconsistent.ambiguous
    assert inconsistent.certified is False


def test_limit_and_unavailable_positive_definite_worlds_remain_unqualified():
    limited = find_witnesses(np.eye(7), np.zeros(7), np.zeros((7, 7)), np.zeros(7))
    assert limited.disposition == "witness_dimension_limit"
    assert not limited.certified
    negative = find_witnesses(-np.eye(2), [0.0, 0.0], np.zeros((2, 2)), [0.1, 0.1])
    assert negative.admissible_spd_matrices == 0
    assert not negative.ambiguous
    assert not negative.certified
