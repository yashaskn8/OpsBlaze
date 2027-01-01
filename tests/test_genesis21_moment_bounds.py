"""Verified uncertainty preservation under explicitly submitted moment bounds."""

from fractions import Fraction
from itertools import product

import numpy as np
import pytest

from scripts.genesis21_moment_bounds import identify


def q(value):
    return Fraction.from_float(float(value))


def test_exact_corner_and_interior_population_coefficients_remain_possible():
    # Use exact rational arithmetic rather than the candidate's numerical
    # center solve for the independent 2x2 oracle.
    S = np.array([[2.0, 0.75], [0.75, 1.6]])
    r = np.array([0.0, 0.9])
    E = np.array([[0.01, 0.03], [0.03, 0.06]])
    e = np.array([0.01, 0.04])
    answer = identify(S, r, E, e, margin=0.1)
    assert answer.certified is False
    assert answer.statuses == ("negative", "positive")
    for signs in product((-1.0, 0.0, 1.0), repeat=5):
        a = q(S[0, 0]) + q(E[0, 0]) * q(signs[0])
        b = q(S[0, 1]) + q(E[0, 1]) * q(signs[1])
        c = q(S[1, 1]) + q(E[1, 1]) * q(signs[2])
        u = q(r[0]) + q(e[0]) * q(signs[3])
        v = q(r[1]) + q(e[1]) * q(signs[4])
        det = a * c - b * b
        for interval, z in zip(
            answer.intervals,
            ((c * u - b * v) / det, (a * v - b * u) / det),
            strict=True,
        ):
            lo, hi = interval
            assert q(lo) <= z <= q(hi)


def test_singular_and_weak_proxy_do_not_rule_out_edges():
    # Center is mildly invertible but an admissible perturbation is singular.
    weak = identify(
        [[1.0, 0.998], [0.998, 1.0]],
        [1.0, 1.0],
        [[0.0, 0.0], [0.0, 0.01]],
        [0.0, 0.03],
        margin=0.05,
    )
    assert weak.intervals == ((None, None),) * 2
    assert weak.statuses == ("undetermined",) * 2
    assert weak.certified is False


def test_ambiguous_true_slopes_share_one_admitted_moment_box():
    # Opposite direct slopes with the same nominal center. Perturbation
    # budget contains both as well as a practically null effect.
    S = np.array([[1.0, 0.25], [0.25, 1.0]])
    r = np.zeros(2)
    E = np.zeros((2, 2))
    e = np.array([0.8, 0.3])
    out = identify(S, r, E, e, margin=0.1)
    assert out.statuses[0] == "undetermined"
    for effect in [-0.7, 0, 0.7]:
        truth = np.array([effect, 0.0])
        assert np.all(np.abs(S @ truth - r) <= e)
        lo, hi = out.intervals[0]
        assert lo <= effect <= hi


def test_permuting_variables_and_error_bounds_preserves_answer():
    S = np.array([[1.8, 0.2, 0.4], [0.2, 1.4, 0.35], [0.4, 0.35, 1.7]])
    r = np.array([0.45, 0.53, -0.77])
    E = np.full((3, 3), 0.02)
    e = np.array([0.02, 0.01, 0.085])
    out = identify(S, r, E, e, margin=0.1)
    p = np.array([2, 0, 1])
    perm = identify(S[np.ix_(p, p)], r[p], E[np.ix_(p, p)], e[p], margin=0.1)
    assert perm.statuses == tuple(out.statuses[i] for i in p)
    np.testing.assert_allclose(
        perm.intervals, [out.intervals[i] for i in p], atol=1e-12
    )


def test_reject_invalid_calibration_contract():
    S = np.eye(2)
    r = np.zeros(2)
    E = np.zeros((2, 2))
    e = np.zeros(2)
    for args in (
        (S, r, E, -np.ones(2)),
        (S, r, np.array([[0.0, 0.2], [0.1, 0.0]]), e),
        (np.array([[1.0, 0.3], [0.0, 1.0]]), r, E, e),
        (S, r, E, [np.nan, 0.0]),
        (S, r, E, [0.0]),
    ):
        with pytest.raises(ValueError):
            identify(*args)
    with pytest.raises(ValueError):
        identify(S, r, E, e, margin=True)


def test_tight_calibration_can_establish_practical_null_but_not_exact_absence():
    exact = identify(np.eye(2), [0.0, 0.72], np.zeros((2, 2)), [0.0, 0.0], margin=0.05)
    assert exact.statuses == ("within_margin", "positive")
    assert exact.certified is False
    no_absence = identify(
        np.eye(2), [0.0, 0.72], np.zeros((2, 2)), [0.0, 0.0], margin=0.0
    )
    assert no_absence.statuses[0] == "undetermined"


def test_scope_wrapper_and_checked_budget_reduction_never_assert_actual_evidence():
    from dataclasses import replace

    from scripts.genesis21_moment_scope import (
        CalibratedMomentDeclaration,
        scoped_identify,
        suggest_evidence,
    )

    declaration = CalibratedMomentDeclaration(
        ("direct", "shared"),
        "mock-independent-fixture",
        "exact mock moments",
        True,
        True,
        True,
        True,
    )
    S = np.array([[2.0, 0.75], [0.75, 1.6]])
    r = np.array([0.0, 0.9])
    E = np.ones((2, 2)) * 0.35
    e = np.ones(2) * 0.1
    assert scoped_identify(S, r, E, e).disposition == "unresolved_declared_calibration"
    for invalid in (
        replace(declaration, sampling_uncertainty_included=False),
        replace(declaration, calibration_reference=""),
        replace(declaration, residual_model_and_omitted_cause_budget_included=False),
        replace(declaration, coefficient_ids=("direct", "direct")),
    ):
        out = scoped_identify(S, r, E, e, declaration=invalid)
        assert out.intervals == ((None, None),) * 2
        assert out.certified is False
    out = scoped_identify(S, r, None, e, declaration=declaration)
    assert out.disposition == "missing_uncertainty_budget"
    req = suggest_evidence(
        S, r, E, e, declaration=declaration, coefficient="direct", margin=0.1
    )
    assert req.current_status == "undetermined"
    assert req.certified is False
    assert 0 <= req.demonstrably_sufficient_common_multiplier < 1
    prospective = identify(
        S,
        r,
        E * req.demonstrably_sufficient_common_multiplier,
        e * req.demonstrably_sufficient_common_multiplier,
        margin=0.1,
    )
    assert prospective.statuses[0] == req.status_at_proposed_reduction == "negative"
    assert (
        scoped_identify(S, r, E, e, declaration=declaration, margin=0.1).statuses[0]
        == "undetermined"
    )
