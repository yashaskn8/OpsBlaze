"""Independent rational containment, exact dual and evidence-selection controls."""

from fractions import Fraction
from itertools import product
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from scripts.genesis21_moment_bounds import identify as componentwise
from scripts.genesis21_moment_scope import CalibratedMomentDeclaration
from scripts.genesis22_evidence_plan import ProspectivePackage, plan
from scripts.genesis22_orthant_bounds import identify


def q(v):
    return Fraction.from_float(float(v))


def test_orthant_outer_box_contains_exact_symmetric_perturbations_and_tightens():
    S = np.array([[1.7, 0.8], [0.8, 1.5]])
    r = np.array([0.3, 1.0])
    E = np.array([[0.03, 0.08], [0.08, 0.12]])
    e = np.array([0.03, 0.08])
    base = componentwise(S, r, E, e, margin=0.1)
    alt = identify(S, r, E, e, margin=0.1)
    assert not alt.certified
    for (a, b), (c, d) in zip(base.intervals, alt.intervals, strict=True):
        assert a <= c <= d <= b
    assert sum(d - c for c, d in alt.intervals) < sum(b - a for a, b in base.intervals)
    for signs in product((-1.0, 0.0, 1.0), repeat=5):
        a = q(S[0, 0]) + q(E[0, 0]) * q(signs[0])
        b = q(S[0, 1]) + q(E[0, 1]) * q(signs[1])
        c = q(S[1, 1]) + q(E[1, 1]) * q(signs[2])
        u = q(r[0]) + q(e[0]) * q(signs[3])
        v = q(r[1]) + q(e[1]) * q(signs[4])
        det = a * c - b * b
        for (lo, hi), z in zip(
            alt.intervals, ((c * u - b * v) / det, (a * v - b * u) / det), strict=True
        ):
            assert q(lo) <= z <= q(hi)


def test_exact_dual_can_bound_weak_proxy_only_with_declared_structural_box():
    S = np.array([[1.0, 0.998], [0.998, 1.0]])
    r = np.array([1.0, 1.0])
    E = np.array([[0.0, 0.0], [0.0, 0.01]])
    e = np.array([0.0, 0.03])
    assert componentwise(S, r, E, e).intervals == ((None, None),) * 2
    G = np.vstack([np.eye(2), -np.eye(2)])
    h = np.ones(4) * 2.0
    alt = identify(S, r, E, e, constraints=(G, h))
    assert not alt.certified
    assert all(
        lo is not None and hi is not None and lo >= -2.000001 and hi <= 2.000001
        for lo, hi in alt.intervals
    )
    assert all(lo <= 0.5 <= hi for lo, hi in alt.intervals)


def test_inconsistent_structural_declaration_withholds_instead_of_vacuous_truth():
    S = np.eye(2)
    r = np.array([0.2, 0.3])
    E = np.zeros((2, 2))
    e = np.zeros(2)
    G = np.array([[1.0, 0.0], [-1.0, 0.0]])
    out = identify(S, r, E, e, constraints=(G, [0.0, -1.0]))
    assert out.statuses == ("undetermined",) * 2
    assert out.intervals == ((None, None),) * 2
    assert out.disposition == "inconsistent_declared_region"


def test_bogus_lp_marginals_do_not_force_false_exclusion():
    S = np.array([[1.7, 0.8], [0.8, 1.5]])
    r = np.array([0.3, 1.0])
    E = np.array([[0.03, 0.08], [0.08, 0.12]])
    e = np.array([0.03, 0.08])
    beta = np.linalg.solve(S, r)

    def faulty(*args, **kwargs):
        del args
        A = kwargs["A_ub"]
        return SimpleNamespace(
            success=True,
            status=0,
            ineqlin=SimpleNamespace(marginals=np.full(len(A), -700.0)),
        )

    with patch("scripts.genesis22_orthant_bounds.linprog", side_effect=faulty):
        out = identify(S, r, E, e)
    assert all(lo <= b <= hi for (lo, hi), b in zip(out.intervals, beta, strict=True))
    assert out.certified is False


def declaration():
    return CalibratedMomentDeclaration(
        ("direct", "nuisance"),
        "mock independent calibration",
        "mock exact center",
        True,
        True,
        True,
        True,
    )


def test_targeted_evidence_selection_beats_largest_irrelevant_budget_reduction():
    S = np.eye(2)
    r = np.array([0.5, 0.2])
    E = np.zeros((2, 2))
    e = np.array([0.45, 10.0])
    choices = [
        ProspectivePackage(
            "direct-rhs", "prospective mock", 1, E, np.array([0.01, 10.0])
        ),
        ProspectivePackage(
            "nuisance-rhs", "prospective mock", 1, E, np.array([0.45, 0.01])
        ),
        ProspectivePackage("too-expensive", "prospective mock", 2, E, np.zeros(2)),
        ProspectivePackage("unsubstantiated", "", 1, E, np.zeros(2)),
        ProspectivePackage("not-a-reduction", "mock", 1, E, np.array([0.01, 11.0])),
    ]
    result = plan(
        S,
        r,
        E,
        e,
        declaration=declaration(),
        packages=choices,
        targets=(0,),
        budget=1,
        margin=0.1,
    )
    assert result.selected == "direct-rhs"
    assert result.current[0][0] < 0.1
    assert result.projected[0][0] > 0.1
    assert result.status == "conditional_prospective_gain"
    assert len(result.considered) == 2
    assert result.certified is False
    unsourced = plan(
        S, r, E, e, declaration=None, packages=choices, targets=(0,), budget=1
    )
    assert unsourced.selected is None
    invalid = plan(
        S,
        r,
        E,
        e,
        declaration=declaration(),
        packages=choices,
        targets=(0,),
        budget=1,
        structural=(np.eye(2), np.zeros(2)),
    )
    assert invalid.selected is None
    assert invalid.status == "unresolved_structural_provenance"
    with pytest.raises(ValueError):
        plan(
            S,
            r,
            E,
            e,
            declaration=declaration(),
            packages=choices,
            targets=(0,),
            budget=True,
        )
