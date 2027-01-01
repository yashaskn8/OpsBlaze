"""Sound conditional outer coefficient bounds using verified orthant LP proposals.

Componentwise moment uncertainty is relaxed to independent row perturbations.
For every sign orthant, abs(beta)=diag(sign) beta; hence every feasible
solution must lie in a linear polytope. This can include extra solutions,
especially when the underlying perturbation must be symmetric. Numerical LP
answers alone never remove a possible coefficient. Verified dual/Farkas
witnesses and exact rational residual correction control the enclosure.
"""

from fractions import Fraction
from itertools import product

import numpy as np
from scipy.optimize import linprog

from scripts.genesis21_moment_bounds import (
    CoefficientBounds,
    _dot,
    _matrix,
    _outward,
    _q,
)
from scripts.genesis21_moment_bounds import identify as componentwise


def _solve_exact(columns, target):
    """Solve a possibly rectangular full-column-rank rational linear system."""
    m = len(target)
    k = len(columns)
    if not k:
        return [] if not any(target) else None
    if k > m:
        return None
    a = [[columns[j][i] for j in range(k)] + [target[i]] for i in range(m)]
    for j in range(k):
        pos = next((i for i in range(j, m) if a[i][j]), None)
        if pos is None:
            return None
        a[j], a[pos] = a[pos], a[j]
        pivot = a[j][j]
        a[j] = [z / pivot for z in a[j]]
        for i in range(m):
            if i != j and a[i][j]:
                factor = a[i][j]
                a[i] = [x - factor * y for x, y in zip(a[i], a[j], strict=True)]
    if any(any(row[:k]) or row[k] for row in a[k:]):
        return None
    y = [a[i][-1] for i in range(k)]
    return y if all(v >= 0 for v in y) else None


def _lift(A, b, guess, target, box, *, farkas=False):
    """Verify a dual upper bound, including any residual through prior bounds."""
    if guess is None or not np.isfinite(guess).all():
        return None
    y = [max(_q(v), Fraction()) for v in guess]
    transpose = list(zip(*A, strict=True))

    def evaluate(weights):
        d = [c - _dot(weights, col) for c, col in zip(target, transpose, strict=True)]
        value = _dot(b, weights)
        for v, (lo, hi) in zip(d, box, strict=True):
            if not v:
                continue
            endpoint = hi if v > 0 else lo
            if endpoint is None:
                return None
            value += v * endpoint
        return value

    ans = evaluate(y)
    if ans is not None:
        # For Farkas, c=0; a strictly negative upper bound excludes the
        # orthant because zero cannot be less than this upper bound.
        return ans
    # Without prior finite endpoints exact equality is required. Numerical
    # LP positive support proposes a basic solution. Re-solve it exactly.
    cols = [tuple(row) + ((Fraction(1),) if farkas else ()) for row in A]
    dest = list(target) + ([Fraction(1)] if farkas else [])
    support = [i for i in np.argsort(-np.asarray(guess)) if guess[i] > 1e-10]
    exact = _solve_exact([cols[i] for i in support], dest)
    if exact is None:
        return None
    reconstructed = [Fraction()] * len(A)
    for i, z in zip(support, exact, strict=True):
        reconstructed[i] = z
    if any(
        _dot(reconstructed, col) != t for col, t in zip(transpose, target, strict=True)
    ):
        return None
    return _dot(reconstructed, b)


def _polytope(S, r, E, e, sign, box, structural):
    n = len(r)
    A = []
    b = []
    for i in range(n):
        A.append([S[i][j] - E[i][j] * sign[j] for j in range(n)])
        b.append(r[i] + e[i])
        A.append([-S[i][j] - E[i][j] * sign[j] for j in range(n)])
        b.append(e[i] - r[i])
    for i, z in enumerate(sign):
        unit = [Fraction(j == i) for j in range(n)]
        A.append([-u * z for u in unit])
        b.append(Fraction())
        lo, hi = box[i]
        if lo is not None:
            A.append([-u for u in unit])
            b.append(-lo)
        if hi is not None:
            A.append(unit)
            b.append(hi)
    if structural:
        g, h = structural
        A.extend(g)
        b.extend(h)
    return A, b


def _as_float(A, b):
    try:
        a = np.asarray(A, dtype=float)
        v = np.asarray(b, dtype=float)
    except (ValueError, OverflowError):
        return None
    return (a, v) if np.isfinite(a).all() and np.isfinite(v).all() else None


def _infeasibility(A, b, flt, box):
    a, y = flt
    target = [Fraction()] * len(A[0])
    # Any nonnegative multipliers suffice if their verified bound on zero is
    # negative. The extra normalization is only a numerical proposal aid.
    out = linprog(
        y,
        A_eq=np.vstack([a.T, np.ones(len(a))]),
        b_eq=np.r_[np.zeros(a.shape[1]), 1.0],
        bounds=(0, None),
        method="highs",
    )
    if not out.success:
        return False
    value = _lift(A, b, out.x, target, box, farkas=True)
    return value is not None and value < 0


def _bigrade(lo, hi, margin):
    if lo is not None and lo > margin:
        return "positive"
    if hi is not None and hi < -margin:
        return "negative"
    if lo is not None and hi is not None and lo >= -margin and hi <= margin:
        return "within_margin"
    return "undetermined"


def identify(gram, rhs, gram_error, rhs_error, *, margin=0.0, constraints=None):
    """Union exact-checked outer orthant boxes under declared moment budgets.

    constraints, when supplied, is (G,h) with independently justified G beta
    <= h. It is not inferred from data or authenticated here. The function
    only computes conditional consequences, never causal certificates.
    """
    old = componentwise(gram, rhs, gram_error, rhs_error, margin=margin)
    n = len(old.intervals)

    def fallback(reason):
        return CoefficientBounds(old.intervals, old.statuses, reason)

    if n > 8:
        return fallback("orthant_dimension_limit")
    S, E = (_matrix(np.asarray(v, dtype=float)) for v in (gram, gram_error))
    r, e = ([_q(v) for v in values] for values in (rhs, rhs_error))
    box = tuple(
        tuple(None if x is None else _q(x) for x in interval)
        for interval in old.intervals
    )
    structural = None
    if constraints is not None:
        G, h = (np.asarray(z, dtype=float) for z in constraints)
        if (
            G.ndim != 2
            or G.shape[1] != n
            or G.shape[0] > 32
            or h.shape != (len(G),)
            or not np.isfinite(G).all()
            or not np.isfinite(h).all()
        ):
            raise ValueError("finite bounded declared structural inequalities required")
        structural = (_matrix(G), list(map(_q, h)))
    options = [
        (-1,)
        if hi is not None and hi < 0
        else (1,)
        if lo is not None and lo > 0
        else (-1, 1)
        for lo, hi in box
    ]
    orthants = list(product(*options))
    if len(orthants) > 128:
        return fallback("orthant_count_limit")
    panels = []
    for sign in orthants:
        A, b = _polytope(S, r, E, e, sign, box, structural)
        flt = _as_float(A, b)
        if flt is None:
            panels.append(box)
            continue
        a, v = flt
        possible = linprog(
            np.zeros(n), A_ub=a, b_ub=v, bounds=(None, None), method="highs"
        )
        if possible.status == 2 and _infeasibility(A, b, flt, box):
            continue
        if not possible.success:
            panels.append(box)
            continue
        panel = []
        for j, (lo, hi) in enumerate(box):
            bounds = []
            for direction, prior in ((-1, lo), (1, hi)):
                target = [Fraction(direction * (i == j)) for i in range(n)]
                opt = linprog(
                    -np.asarray(target, dtype=float),
                    A_ub=a,
                    b_ub=v,
                    bounds=(None, None),
                    method="highs",
                )
                value = (
                    _lift(A, b, -opt.ineqlin.marginals, target, box)
                    if opt.success
                    else None
                )
                candidate = direction * value if value is not None else prior
                if prior is not None and candidate is not None:
                    candidate = (
                        max(prior, candidate)
                        if direction < 0
                        else min(prior, candidate)
                    )
                bounds.append(candidate)
            panel.append(tuple(bounds))
        panels.append(tuple(panel))
    if not panels:
        # Never issue a positive claim about the actual structural system
        # from an empty/contradictory declared region.
        return CoefficientBounds(
            ((None, None),) * n, ("undetermined",) * n, "inconsistent_declared_region"
        )
    intervals = []
    grades = []
    radius = _q(margin)
    for j in range(n):
        lo = [panel[j][0] for panel in panels]
        hi = [panel[j][1] for panel in panels]
        low = None if any(x is None for x in lo) else min(lo)
        high = None if any(x is None for x in hi) else max(hi)
        if low is not None and high is not None and low > high:
            return fallback("unresolved_numeric_region")
        l = _outward(low, True) if low is not None else None
        h = _outward(high, False) if high is not None else None
        intervals.append((l, h))
        # Use the actual outward reported endpoints for the practical grade.
        grades.append(
            _bigrade(
                _q(l) if l is not None else None,
                _q(h) if h is not None else None,
                radius,
            )
        )
    return CoefficientBounds(
        tuple(intervals), tuple(grades), "conditional_orthant_outer_enclosure"
    )
