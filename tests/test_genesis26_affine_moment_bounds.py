"""Exact joint calibration-polytope and true coefficient containment oracles."""

from fractions import Fraction

import numpy as np

from scripts.genesis26_affine_moment_bounds import (
    baseline,
    identify,
    joint_baseline,
    project,
)


def q(x):
    return Fraction.from_float(float(x))


def test_joint_calibration_equality_collapses_entire_correlated_error_map():
    S = np.eye(2)
    r = np.array([0.4, 0.7])
    D = np.array([[[0.2, 0.3], [0.3, -0.2]], [[0.2, 0.3], [0.3, -0.2]]])
    V = np.array([[0.1, 0.3], [0.1, 0.3]])
    bounds = [[-1.0, 1.0], [-1.0, 1.0]]
    A = [[1.0, 1.0]]
    projection = project(S, r, D, V, bounds, A, [0.0], [0.0])
    assert projection.vertices == 2
    np.testing.assert_array_equal(projection.gram, S)
    np.testing.assert_array_equal(projection.rhs, r)
    assert not np.any(projection.gram_error)
    assert not np.any(projection.rhs_error)
    out = identify(S, r, D, V, bounds, A, [0.0], [0.0], margin=0.1)
    assert out.statuses == ("positive", "positive")
    assert not out.certified


def test_contradictory_observed_calibration_constraints_withhold_every_claim():
    S = np.eye(2)
    r = [0.3, 0.2]
    D = [[[0.1, 0.0], [0.0, 0.1]]]
    V = [[0.1, 0.0]]
    out = identify(S, r, D, V, [[-1.0, 1.0]], [[1.0]], [1.5], [1.6])
    assert out.intervals == ((None, None),) * 2
    assert out.statuses == ("undetermined", "undetermined")
    assert out.leaves == 0
    assert not out.certified


def test_shared_affine_calibration_recovers_known_response_from_loose_independent_box():
    # Every true G = I+tD is SPD for |t|<=1, but independent entry ranges
    # can manufacture incompatible near-singular matrices. The RHS error
    # is independently known to move coherently with the same t.
    S = np.eye(2)
    r = np.array([0.6, 0.7])
    D = np.array([[[0.54, 0.72], [0.72, -0.54]]])
    V = np.array([[0.54 * 0.6 + 0.72 * 0.7, 0.72 * 0.6 - 0.54 * 0.7]])
    args = (S, r, D, V, [[-1.0, 1.0]])
    prior = baseline(*args, margin=0.1)
    strong = joint_baseline(*args, margin=0.1)
    out = identify(*args, margin=0.1)
    assert not out.certified
    assert out.statuses == ("positive", "positive")
    for j in range(2):
        lo, hi = out.intervals[j]
        assert lo <= r[j] <= hi
        a, b = strong.intervals[j]
        if a is not None:
            assert a <= lo
        if b is not None:
            assert hi <= b
    assert prior.statuses != out.statuses or strong.statuses != out.statuses


def test_exact_rational_grid_inside_actual_noisy_observation_polytope():
    S = np.array([[1.4, 0.2], [0.2, 1.6]])
    r = np.array([0.3, 0.45])
    D = np.array([[[0.3, -0.1], [-0.1, 0.2]], [[0.15, 0.2], [0.2, -0.1]]])
    V = np.array([[0.2, -0.1], [-0.1, 0.05]])
    bounds = [[-1.0, 1.0], [-1.0, 1.0]]
    A = [[0.5, 0.5], [0.5, -0.5]]
    lower = [-0.4, -0.35]
    upper = [0.45, 0.3]
    result = identify(S, r, D, V, bounds, A, lower, upper)
    checked = 0
    for i in range(-8, 9):
        for j in range(-8, 9):
            t = [Fraction(i, 8), Fraction(j, 8)]
            y0 = (t[0] + t[1]) / 2
            y1 = (t[0] - t[1]) / 2
            if not q(lower[0]) <= y0 <= q(upper[0]) or not q(lower[1]) <= y1 <= q(
                upper[1]
            ):
                continue
            G = [
                [
                    q(S[a, b]) + sum(q(D[k, a, b]) * t[k] for k in range(2))
                    for b in range(2)
                ]
                for a in range(2)
            ]
            u, v = [
                q(r[a]) + sum(q(V[k, a]) * t[k] for k in range(2)) for a in range(2)
            ]
            a, b, c = G[0][0], G[0][1], G[1][1]
            det = a * c - b * b
            assert a > 0 and det > 0
            beta = ((c * u - b * v) / det, (a * v - b * u) / det)
            for (lo, hi), real in zip(result.intervals, beta, strict=True):
                assert lo is None or q(lo) <= real
                assert hi is None or real <= q(hi)
            checked += 1
    assert checked >= 40
    assert not result.certified


def test_constructive_affine_opposite_worlds_replay_exactly_and_observation_can_remove_ambiguity():
    from scripts.genesis26_affine_ambiguity import find_witnesses

    S = np.eye(2)
    r = np.array([0.0, 0.5])
    D = np.zeros((1, 2, 2))
    V = np.array([[1.0, 0.0]])
    bounds = [[-1.0, 1.0]]
    witness = find_witnesses(S, r, D, V, bounds, margin=0.1)
    assert {w.coordinate for w in witness.ambiguous} == {0}
    for pair in witness.ambiguous:
        assert pair.lower_world.practical_class == "negative"
        assert pair.higher_world.practical_class == "positive"
        for world in (pair.lower_world, pair.higher_world):
            t = Fraction(world.nuisance[0])
            assert -1 <= t <= 1
            G = [[Fraction(v) for v in row] for row in world.gram]
            rhs = list(map(Fraction, world.rhs))
            beta = list(map(Fraction, world.coefficients))
            assert G == [[Fraction(1), Fraction(0)], [Fraction(0), Fraction(1)]]
            assert rhs == [t, Fraction(1, 2)]
            assert all(
                sum(a * b for a, b in zip(row, beta, strict=True)) == v
                for row, v in zip(G, rhs, strict=True)
            )
    resolved = find_witnesses(S, r, D, V, bounds, [[1.0]], [0.4], [0.6], margin=0.1)
    assert not resolved.ambiguous
    assert not resolved.certified
    actual = identify(S, r, D, V, bounds, [[1.0]], [0.4], [0.6], margin=0.1)
    assert actual.statuses == ("positive", "positive")


def test_scope_refuses_missing_affine_map_and_actual_observation_declarations():
    from dataclasses import replace

    from scripts.genesis26_affine_moment_scope import (
        AffineCalibrationDeclaration,
        scoped_identify,
    )

    S = np.eye(2)
    r = np.array([0.4, 0.7])
    D = np.zeros((1, 2, 2))
    V = np.array([[0.1, 0.1]])
    bounds = [[-1.0, 1.0]]
    d = AffineCalibrationDeclaration(
        ("direct", "shared"),
        ("drift",),
        "mock independent affine map",
        "mock moments",
        ("mock scalar calibration",),
        (1,),
        True,
        True,
        True,
        True,
    )
    out = scoped_identify(
        S, r, D, V, bounds, [[1.0]], [0.1], [0.2], declaration=d, measurement_budget=1
    )
    assert out.statuses == ("positive", "positive")
    assert not out.certified
    for invalid, cost in (
        (None, 1),
        (replace(d, affine_map_reference=""), 1),
        (replace(d, correlation_model_justified=False), 1),
        (replace(d, observation_references=()), 1),
        (d, 0),
        (d, True),
    ):
        out = scoped_identify(
            S,
            r,
            D,
            V,
            bounds,
            [[1.0]],
            [0.1],
            [0.2],
            declaration=invalid,
            measurement_budget=cost,
        )
        assert out.statuses == ("undetermined", "undetermined")
        assert out.intervals == ((None, None),) * 2
        assert not out.certified
