"""Verified symmetric moment-envelope cuts beyond row-independent orthants.

A Gram error D is symmetric. For every real vector z, any solution of
(S+D) beta = r+v necessarily satisfies
  |z'(S beta-r)| <= sum_i Eii |zi betai|
  + sum_{i<j} Eij |zi betaj + zj betai| + sum_i ei |zi|.
Unlike independent row perturbations, the same offdiagonal error enters two
equations. Rational affine upper hulls over already verified orthant boxes
convert this necessary inequality into sound LP cuts. Numerical optimization
only proposes directions, bounds and certificates. No causal identification
or proof of the real-world calibration is implied.
"""

from fractions import Fraction
from itertools import combinations, product

import numpy as np
from scipy.optimize import linprog

from scripts.genesis21_moment_bounds import (
    CoefficientBounds,
    _dot,
    _matrix,
    _outward,
    _q,
)
from scripts.genesis22_orthant_bounds import (
    _as_float,
    _bigrade,
    _infeasibility,
    _lift,
    _polytope,
    identify as orthants,
)


def _orthant_box(box, sign):
    return tuple(
        (max(lo, Fraction()) if lo is not None else Fraction(), hi)
        if s > 0
        else (lo, min(hi, Fraction()) if hi is not None else Fraction())
        for (lo, hi), s in zip(box, sign, strict=True)
    )


def _upper_abs(linear, box, sign):
    """Exact upper chord, or sign-aware triangle if any endpoint unbounded."""
    low = high = Fraction()
    triangle = [abs(v) * s for v, s in zip(linear, sign, strict=True)]
    for v, (lo, hi) in zip(linear, box, strict=True):
        if not v:
            continue
        a, b = (lo, hi) if v > 0 else (hi, lo)
        if low is not None:
            low = None if a is None else low + v * a
        if high is not None:
            high = None if b is None else high + v * b
    if low is not None and low >= 0:
        return list(linear), Fraction()
    if high is not None and high <= 0:
        return [-v for v in linear], Fraction()
    if low is None or high is None:
        return triangle, Fraction()
    if high <= low:
        return triangle, Fraction()
    slope = (high + low) / (high - low)
    offset = -2 * low * high / (high - low)
    return [slope * v for v in linear], offset


def _cut(S, r, E, e, box, sign, z):
    n = len(r)
    coeff = [Fraction()] * n
    offset = sum((abs(v) * w for v, w in zip(z, e, strict=True)), start=Fraction())
    for i in range(n):
        coeff[i] += E[i][i] * abs(z[i]) * sign[i]
        for j in range(i + 1, n):
            if not E[i][j] or (not z[i] and not z[j]):
                continue
            term = [Fraction()] * n
            term[j] = z[i]
            term[i] = z[j]
            w, c = _upper_abs(term, box, sign)
            for k in (i, j):
                coeff[k] += E[i][j] * w[k]
            offset += E[i][j] * c
    lhs = [_dot(z, col) for col in zip(*S, strict=True)]
    rhs = _dot(z, r)
    return (
        [
            [v - w for v, w in zip(lhs, coeff, strict=True)],
            [-v - w for v, w in zip(lhs, coeff, strict=True)],
        ],
        [rhs + offset, -rhs + offset],
    )


def _directions(box, sign, E, nominal):
    n = len(sign)
    weights = []
    for (lo, hi), p in zip(box, nominal, strict=True):
        mid = abs((lo + hi) / 2) if lo is not None and hi is not None else abs(_q(p))
        weights.append(max(mid, Fraction(1, 1000)))
    scale = max(weights)
    weights = [w / scale for w in weights]
    seen = set()
    for i, j in combinations(range(n), 2):
        if not E[i][j]:
            continue
        for weighted in (False, True):
            z = [Fraction()] * n
            z[i] = sign[i] * (weights[i] if weighted else Fraction(1))
            z[j] = -sign[j] * (weights[j] if weighted else Fraction(1))
            key = tuple(z)
            if key not in seen:
                seen.add(key)
                yield key
    # Multiple coupled rows, not only pairwise cancellation.
    if n > 2:
        for k in range(n):
            z = tuple((1 if i == k else -1) * sign[i] * weights[i] for i in range(n))
            if z not in seen:
                seen.add(z)
                yield z


def _separator(S, r, E, e, beta):
    """Find a violated symmetric support direction, if one can be proposed.

    Even a numerically wrong optimizer direction is harmless: every z
    defines a mathematically valid necessary cut when exact-checked.
    """
    n = len(beta)
    sf = np.asarray(S, dtype=float)
    residual = sf @ beta - np.asarray(r, dtype=float)
    patterns = []
    prices = []
    for i in range(n):
        v = np.zeros(n)
        v[i] = beta[i]
        if E[i][i]:
            patterns.append(v)
            prices.append(float(E[i][i]))
        for j in range(i + 1, n):
            if E[i][j]:
                v = np.zeros(n)
                v[i] = beta[j]
                v[j] = beta[i]
                patterns.append(v)
                prices.append(float(E[i][j]))
        if e[i]:
            v = np.zeros(n)
            v[i] = 1.0
            patterns.append(v)
            prices.append(float(e[i]))
    if not patterns:
        return None
    m = len(patterns)
    matrix = []
    for j, p in enumerate(patterns):
        t = np.zeros(m)
        t[j] = -1.0
        matrix.extend([np.r_[p, t], np.r_[-p, t]])
    if (
        not np.isfinite(residual).all()
        or not np.isfinite(matrix).all()
        or not np.isfinite(prices).all()
    ):
        return None
    result = linprog(
        np.r_[-residual, prices],
        A_ub=matrix,
        b_ub=np.zeros(len(matrix)),
        bounds=[(-1.0, 1.0)] * n + [(0, None)] * m,
        method="highs",
    )
    if result.success and result.fun < -1.0e-8 and np.isfinite(result.x).all():
        z = tuple(map(_q, result.x[:n]))
        return z if any(z) else None
    return None


def _panel(A, b, box, *, collect=False):
    n = len(box)
    flt = _as_float(A, b)
    if flt is None:
        return box, []
    a, v = flt
    possible = linprog(np.zeros(n), A_ub=a, b_ub=v, bounds=(None, None), method="highs")
    if possible.status == 2 and _infeasibility(A, b, flt, box):
        return None, []
    if not possible.success:
        return box, []
    panel = []
    proposals = []
    for j, (lo, hi) in enumerate(box):
        bounds = []
        for direction, prior in ((-1, lo), (1, hi)):
            target = [Fraction(direction * (i == j)) for i in range(n)]
            out = linprog(
                -np.asarray(target, dtype=float),
                A_ub=a,
                b_ub=v,
                bounds=(None, None),
                method="highs",
            )
            candidate = prior
            if out.success:
                value = _lift(A, b, -out.ineqlin.marginals, target, box)
                if value is not None:
                    q = direction * value
                    candidate = (
                        q
                        if prior is None
                        else max(prior, q)
                        if direction < 0
                        else min(prior, q)
                    )
                if collect:
                    proposals.append(out.x)
            bounds.append(candidate)
        if bounds[0] is not None and bounds[1] is not None and bounds[0] > bounds[1]:
            return box, []
        panel.append(tuple(bounds))
    return tuple(panel), proposals


def identify(gram, rhs, gram_error, rhs_error, *, margin=0.0, constraints=None):
    """Tighten the existing orthant outer enclosure, assuming symmetric D.

    Any independently established structural inequalities G beta <= h must
    be supplied explicitly. No coefficients are assumed absent or signed.
    Returns conditional outer intervals with certified=False.
    """
    old = orthants(
        gram, rhs, gram_error, rhs_error, margin=margin, constraints=constraints
    )
    n = len(old.intervals)
    if n > 8 or old.disposition == "inconsistent_declared_region":
        return old
    S, E = (_matrix(np.asarray(x, dtype=float)) for x in (gram, gram_error))
    r, e = ([_q(v) for v in x] for x in (rhs, rhs_error))
    initial = tuple(
        tuple(None if v is None else _q(v) for v in interval)
        for interval in old.intervals
    )
    options = [
        (-1,)
        if hi is not None and hi < 0
        else (1,)
        if lo is not None and lo > 0
        else (-1, 1)
        for lo, hi in initial
    ]
    if np.prod([len(o) for o in options]) > 128:
        return old
    structural = None
    if constraints is not None:
        G, h = constraints
        structural = (_matrix(np.asarray(G, dtype=float)), list(map(_q, h)))
    try:
        nominal = np.linalg.solve(np.asarray(gram, dtype=float), rhs)
        if not np.isfinite(nominal).all():
            nominal = np.ones(n)
    except np.linalg.LinAlgError:
        nominal = np.ones(n)
    panels = []
    for sign in product(*options):
        box = _orthant_box(initial, sign)
        A, b = _polytope(S, r, E, e, sign, box, structural)
        vectors = list(_directions(box, sign, E, nominal))
        for z in vectors:
            aa, bb = _cut(S, r, E, e, box, sign, z)
            A.extend(aa)
            b.extend(bb)
        panel, points = _panel(A, b, box, collect=True)
        if panel is None:
            continue
        # Tightened verified box enables smaller absolute-value chords.
        # Adversarial LP extremizers propose additional coupled-row directions.
        for x in points:
            z = _separator(S, r, E, e, x)
            if z is not None and z not in vectors:
                vectors.append(z)
        A, b = _polytope(S, r, E, e, sign, panel, structural)
        for z in vectors:
            aa, bb = _cut(S, r, E, e, panel, sign, z)
            A.extend(aa)
            b.extend(bb)
        refined, _ = _panel(A, b, panel)
        if refined is not None:
            panels.append(refined)
    if not panels:
        return CoefficientBounds(
            ((None, None),) * n,
            ("undetermined",) * n,
            "inconsistent_symmetric_declared_region",
        )
    intervals = []
    statuses = []
    for j in range(n):
        lows = [p[j][0] for p in panels]
        highs = [p[j][1] for p in panels]
        lo = None if any(x is None for x in lows) else min(lows)
        hi = None if any(x is None for x in highs) else max(highs)
        if lo is not None and hi is not None and lo > hi:
            return old
        lower = _outward(lo, True) if lo is not None else None
        h = _outward(hi, False) if hi is not None else None
        intervals.append((lower, h))
        statuses.append(
            _bigrade(
                _q(lower) if lower is not None else None,
                _q(h) if h is not None else None,
                _q(margin),
            )
        )
    return CoefficientBounds(
        tuple(intervals),
        tuple(statuses),
        "conditional_symmetric_support_outer_enclosure",
    )
