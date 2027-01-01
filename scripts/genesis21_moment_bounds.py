"""Conditional partial identification under independently bounded moment error.

Given center matrix S and moment r, a caller supplies absolute componentwise
error bounds E and e for the relation (S + D) beta = r + v, |D|<=E, |v|<=e.
These must include all sampling, calibration, modeling and residual
confounding uncertainty that the intended scientific interpretation needs.

The returned box encloses *all* solutions consistent with that declared
contract when exact rational arithmetic verifies a contraction majorant.
The contract itself is not authenticated or inferred; certified=False.
"""

from dataclasses import dataclass
from fractions import Fraction
from math import inf, isfinite, nextafter

import numpy as np


@dataclass(frozen=True)
class CoefficientBounds:
    intervals: tuple[tuple[float | None, float | None], ...]
    statuses: tuple[str, ...]
    disposition: str
    certified: bool = False


def _q(value):
    return Fraction.from_float(float(value))


def _matrix(a):
    return [[_q(v) for v in row] for row in a]


def _dot(a, b):
    return sum((u * v for u, v in zip(a, b, strict=True)), start=Fraction())


def _outward(q, lower):
    try:
        f = float(q)
    except OverflowError:
        return None
    if not isfinite(f):
        return None
    if (lower and _q(f) > q) or (not lower and _q(f) < q):
        f = nextafter(f, -inf if lower else inf)
    return f if isfinite(f) else None


def _verified_box(S, r, E, e, R, c):
    # Exact rational evaluations of the *submitted float bytes*. No tolerance
    # may turn an unverified numerical approximation into an outward bound.
    s, delta, ri = _matrix(S), _matrix(E), _matrix(R)
    center, rv, ev = ([_q(v) for v in values] for values in (c, r, e))
    n = len(center)
    st = list(zip(*s, strict=True))
    delt = list(zip(*delta, strict=True))
    ar = [[abs(v) for v in row] for row in ri]
    residual = [abs(v - _dot(row, center)) for row, v in zip(s, rv, strict=True)]
    abscenter = list(map(abs, center))
    drive = [
        v + w + _dot(row, abscenter)
        for v, w, row in zip(ev, residual, delta, strict=True)
    ]
    K = [
        [
            abs(Fraction(i == j) - _dot(ri[i], st[j])) + _dot(ar[i], delt[j])
            for j in range(n)
        ]
        for i in range(n)
    ]
    d = [_dot(row, drive) for row in ar]
    # Floating proposal is a speed optimization only; verification below is
    # exact and refuses a false box even near singularity.
    try:
        kf = np.asarray(K, dtype=float)
        df = np.asarray(d, dtype=float)
        jitter = max(float(df.max()), 1.0) * 1.0e-10
        if not np.isfinite(kf).all() or not np.isfinite(df).all():
            return None
        if np.max(np.abs(np.linalg.eigvals(kf))) >= 1:
            return None
        propose = np.linalg.solve(np.eye(n) - kf, df + jitter) * 1.000001
    except (np.linalg.LinAlgError, OverflowError, ValueError):
        return None
    if not np.isfinite(propose).all() or np.min(propose) <= 0:
        return None
    widths = list(map(_q, propose))
    # Strict positive margin proves rho(K)<1 via weighted infinity norm;
    # all admissible matrices remain nonsingular. No spectral-radius answer
    # from floating point is used as the actual proof.
    if any(w <= _dot(row, widths) + v for w, row, v in zip(widths, K, d, strict=True)):
        return None
    return [(a - w, a + w) for a, w in zip(center, widths, strict=True)]


def identify(gram, rhs, gram_error, rhs_error, *, margin=0.0):
    """Return a sound conditional outer box or unresolved intervals.

    No inferred sensor identity, no calibrated p-value, no proof that the
    actual system obeys a declared moment uncertainty budget. Margin denotes
    the prespecified practically meaningful coefficient size in input units.
    None denotes an unbounded/unsupported endpoint.
    """
    S, r, E, e = (
        np.asarray(v, dtype=float) for v in (gram, rhs, gram_error, rhs_error)
    )
    if (
        S.ndim != 2
        or S.shape[0] != S.shape[1]
        or not 1 <= len(S) <= 48
        or E.shape != S.shape
        or r.shape != (len(S),)
        or e.shape != r.shape
    ):
        raise ValueError("require bounded square Gram and matching error budgets")
    if (
        not all(np.isfinite(v).all() for v in (S, r, E, e))
        or np.any(E < 0)
        or np.any(e < 0)
        or type(margin) is bool
        or not isfinite(margin)
        or margin < 0
        or not np.array_equal(S, S.T)
        or not np.array_equal(E, E.T)
    ):
        raise ValueError(
            "finite symmetric centers, symmetric nonnegative bounds and margin required"
        )
    n = len(S)

    def unresolved(reason):
        return CoefficientBounds(((None, None),) * n, ("undetermined",) * n, reason)

    try:
        # A nonpositive Gram center or uncertain singular matrix isn't a
        # hypothesis we can tighten through inversion.
        if np.linalg.eigvalsh(S).min() <= 0:
            return unresolved("unresolved_center")
        R = np.linalg.inv(S)
        c = np.linalg.solve(S, r)
    except np.linalg.LinAlgError:
        return unresolved("unresolved_center")
    if not np.isfinite(R).all() or not np.isfinite(c).all():
        return unresolved("unresolved_center")
    box = _verified_box(S, r, E, e, R, c)
    if box is None:
        return unresolved("uncertainty_prevents_bound")
    radius = _q(margin)
    intervals = []
    grades = []
    for low, high in box:
        l, h = _outward(low, True), _outward(high, False)
        intervals.append((l, h))
        # Use the exact enclosure for signs; outward endpoint rounding can
        # only widen the display, not change the mathematical guarantee.
        if l is None or h is None:
            grade = "undetermined"
        elif low > radius:
            grade = "positive"
        elif high < -radius:
            grade = "negative"
        elif low >= -radius and high <= radius:
            grade = "within_margin"
        else:
            grade = "undetermined"
        grades.append(grade)
    return CoefficientBounds(
        tuple(intervals), tuple(grades), "conditional_on_unverified_error_budget"
    )
