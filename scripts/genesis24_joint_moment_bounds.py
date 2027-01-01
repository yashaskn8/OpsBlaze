"""Exact-verified joint symmetric Gram-error outer relaxation.

A shared variable Dij enters both affected rows. Its products with beta_i
and beta_j are jointly constrained by rational McCormick inequalities over
verified coordinate bounds. Necessary PSD projections use the definition of
the actual Gram matrix. LP optimization proposes bounds only; exact rational
dual checks retain every feasible coefficient. A deterministic binary
partition tightens one coordinate without assuming either branch.
"""

from fractions import Fraction
from itertools import combinations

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
    identify as orthants,
)


def _layout(E, box):
    n = len(box)
    bounds = list(box)
    dvars = {}
    products = {}
    for i in range(n):
        for j in range(i, n):
            size = E[i][j]
            if not size:
                continue
            dvars[i, j] = len(bounds)
            bounds.append((-size, size))
            for row, col in ((i, j),) if i == j else ((i, j), (j, i)):
                lo, hi = box[col]
                corners = [lo * (-size), lo * size, hi * (-size), hi * size]
                products[row, col] = len(bounds)
                bounds.append((min(corners), max(corners)))
    return tuple(bounds), dvars, products


def _relax(S, r, E, e, box, structural, directions):
    n = len(box)
    bounds, ds, ps = _layout(E, box)
    m = len(bounds)
    A = []
    b = []

    def add(coeff, upper):
        row = [Fraction()] * m
        for j, value in coeff.items():
            row[j] += value
        A.append(row)
        b.append(upper)

    # Exact declared variable ranges.
    for j, (lo, hi) in enumerate(bounds):
        add({j: Fraction(1)}, hi)
        add({j: Fraction(-1)}, -lo)
    # Products of the same offdiagonal variable with each affected coefficient.
    for (i, j), w in ps.items():
        d = ds[min(i, j), max(i, j)]
        lo, hi = box[j]
        ld, ud = bounds[d]
        # w >= lo*d+ld*beta-lo*ld; likewise upper corner.
        add({d: lo, j: ld, w: Fraction(-1)}, lo * ld)
        add({d: hi, j: ud, w: Fraction(-1)}, hi * ud)
        add({w: Fraction(1), d: -hi, j: -ld}, -hi * ld)
        add({w: Fraction(1), d: -lo, j: -ud}, -lo * ud)
    for i in range(n):
        equation = {j: S[i][j] for j in range(n)}
        for j in range(n):
            if (i, j) in ps:
                equation[ps[i, j]] = Fraction(1)
        add(equation, r[i] + e[i])
        add({j: -v for j, v in equation.items()}, e[i] - r[i])
    # Every true Gram is PSD. Finite rational directions give necessary
    # projections, NOT an exact certificate of PSD for an estimated matrix.
    for z in directions:
        coeff = {
            idx: -(z[i] * z[j] * (1 if i == j else 2)) for (i, j), idx in ds.items()
        }
        quadratic = _dot(z, [_dot(row, z) for row in S])
        add(coeff, quadratic)
    if structural:
        G, h = structural
        for row, value in zip(G, h, strict=True):
            add(dict(enumerate(row)), value)
    return A, b, bounds


def _directions(S):
    n = len(S)
    seen = set()
    for i in range(n):
        z = tuple(Fraction(j == i) for j in range(n))
        seen.add(z)
        yield z
    for i, j in combinations(range(n), 2):
        for sign in (-1, 1):
            z = tuple(
                Fraction(1 if k == i else sign if k == j else 0) for k in range(n)
            )
            seen.add(z)
            yield z
    try:
        _, vecs = np.linalg.eigh(np.asarray(S, dtype=float))
        for column in vecs.T[: min(3, n)]:
            z = tuple(map(_q, column))
            if z not in seen:
                yield z
    except (ValueError, np.linalg.LinAlgError, OverflowError):
        pass


def _solve(S, r, E, e, box, structural, directions):
    A, b, extended = _relax(S, r, E, e, box, structural, directions)
    flt = _as_float(A, b)
    if flt is None:
        return box
    a, v = flt
    d = len(extended)
    possible = linprog(np.zeros(d), A_ub=a, b_ub=v, bounds=(None, None), method="highs")
    if possible.status == 2 and _infeasibility(A, b, flt, extended):
        return None
    if not possible.success:
        return box
    panel = []
    for j, (lo, hi) in enumerate(box):
        values = []
        for direction, prior in ((-1, lo), (1, hi)):
            target = [Fraction(direction * (i == j)) for i in range(d)]
            out = linprog(
                -np.asarray(target, dtype=float),
                A_ub=a,
                b_ub=v,
                bounds=(None, None),
                method="highs",
            )
            candidate = prior
            if out.success:
                bound = _lift(A, b, -out.ineqlin.marginals, target, extended)
                if bound is not None:
                    q = direction * bound
                    candidate = max(prior, q) if direction < 0 else min(prior, q)
            values.append(candidate)
        if values[0] > values[1]:
            return box
        panel.append(tuple(values))
    return tuple(panel)


def identify(gram, rhs, gram_error, rhs_error, *, margin=0.0, constraints=None):
    """Conditional outer coefficient enclosure under symmetric PSD Gram uncertainty.

    Existing exact orthant bounds remain the starting verified box. Only
    finite up-to-eight-coordinate problems are jointly refined; other cases
    preserve the existing result. Any structural constraint is explicitly
    conditional and unauthenticated. Never returns a causal certificate.
    """
    old = orthants(
        gram, rhs, gram_error, rhs_error, margin=margin, constraints=constraints
    )
    n = len(old.intervals)
    if n > 8 or any(a is None or b is None for a, b in old.intervals):
        return old
    S, E = (_matrix(np.asarray(z, dtype=float)) for z in (gram, gram_error))
    r, e = ([_q(v) for v in z] for z in (rhs, rhs_error))
    if not any(x for row in E for x in row):
        return old
    box = tuple(tuple(map(_q, interval)) for interval in old.intervals)
    structural = None
    if constraints is not None:
        G, h = constraints
        structural = (_matrix(np.asarray(G, dtype=float)), list(map(_q, h)))
    z = list(_directions(S))
    base = _solve(S, r, E, e, box, structural, z)

    def inconsistent():
        return CoefficientBounds(
            ((None, None),) * n,
            ("undetermined",) * n,
            "inconsistent_joint_declared_region",
        )

    if base is None:
        return inconsistent()
    # Partition where shared uncertain product envelopes have maximal
    # remaining uncertainty. Both branches are retained; no sign is presumed.
    j = max(
        range(n),
        key=lambda k: (base[k][1] - base[k][0])
        * sum((E[i][k] for i in range(n)), start=Fraction()),
    )
    if base[j][0] < base[j][1] and any(E[i][j] for i in range(n)):
        lo, hi = base[j]
        mid = (lo + hi) / 2
        panels = []
        for limits in ((lo, mid), (mid, hi)):
            child = list(base)
            child[j] = limits
            result = _solve(S, r, E, e, tuple(child), structural, z)
            if result is not None:
                panels.append(result)
        if not panels:
            return inconsistent()
        final = tuple(
            (min(p[i][0] for p in panels), max(p[i][1] for p in panels))
            for i in range(n)
        )
    else:
        final = base
    intervals = []
    statuses = []
    for lo, hi in final:
        lower = _outward(lo, True)
        upper = _outward(hi, False)
        intervals.append((lower, upper))
        statuses.append(
            _bigrade(
                _q(lower) if lower is not None else None,
                _q(upper) if upper is not None else None,
                _q(margin),
            )
        )
    return CoefficientBounds(
        tuple(intervals),
        tuple(statuses),
        "conditional_joint_symmetric_psd_outer_enclosure",
    )
