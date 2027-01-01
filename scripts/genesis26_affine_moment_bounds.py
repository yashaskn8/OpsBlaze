"""Verified partial identification with an explicitly calibrated affine error family.

Unknown bounded nuisance t parameterizes correlated Gram/RHS error:
  G(t)=S+sum D_k t_k, q(t)=r+sum V_k t_k, G(t) beta=q(t).
Declared scalar calibration observations constrain L <= A t <= U. No map
or observation is inferred from data or authenticated here.

Enumerate bounded low-dimensional polytope vertices exactly, project all
moment coordinates, and compare existing orthant and same-information joint
affine McCormick relaxations. Subdivide the actual nuisance polytope and
union verified leaf coefficient enclosures; unresolved leaves are retained.
"""

from dataclasses import dataclass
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
from scripts.genesis21_moment_bounds import identify as componentwise
from scripts.genesis22_orthant_bounds import (
    _as_float,
    _bigrade,
    _infeasibility,
    _lift,
    identify as orthants,
)
from scripts.genesis24_joint_moment_bounds import _directions, _layout, _relax
from scripts.genesis25_witness_acquisition import _recenter


@dataclass(frozen=True)
class MomentProjection:
    gram: np.ndarray | None
    rhs: np.ndarray | None
    gram_error: np.ndarray | None
    rhs_error: np.ndarray | None
    vertices: int
    disposition: str
    certified: bool = False


@dataclass(frozen=True)
class AffineIdentification:
    intervals: tuple[tuple[float | None, float | None], ...]
    statuses: tuple[str, ...]
    disposition: str
    leaves: int
    certified: bool = False


def _parse(S, r, D, V, bounds, A, lower, upper):
    S, r, D, V, bounds = (np.asarray(x, dtype=float) for x in (S, r, D, V, bounds))
    if S.ndim != 2 or S.shape[0] != S.shape[1] or not 1 <= len(S) <= 6:
        raise ValueError("bounded square Gram required")
    n = len(S)
    if D.ndim != 3 or not 1 <= len(D) <= 3:
        raise ValueError("one to three calibrated nuisance coordinates required")
    m = len(D)
    if (
        r.shape != (n,)
        or D.shape != (m, n, n)
        or V.shape != (m, n)
        or bounds.shape != (m, 2)
        or not all(np.isfinite(x).all() for x in (S, r, D, V, bounds))
        or not np.array_equal(S, S.T)
        or any(not np.array_equal(x, x.T) for x in D)
        or np.any(bounds[:, 0] > bounds[:, 1])
    ):
        raise ValueError(
            "finite symmetric affine Gram maps and bounded nuisance coordinates required"
        )
    if A is None:
        if lower is not None or upper is not None:
            raise ValueError("missing calibration observation matrix")
        A = np.empty((0, m))
        lower = upper = np.empty(0)
    else:
        A, lower, upper = (np.asarray(x, dtype=float) for x in (A, lower, upper))
        if (
            A.ndim != 2
            or A.shape[1] != m
            or len(A) > 4
            or lower.shape != (len(A),)
            or upper.shape != (len(A),)
            or not all(np.isfinite(x).all() for x in (A, lower, upper))
            or np.any(lower > upper)
        ):
            raise ValueError(
                "bounded actual calibration observation intervals required"
            )
    constraint = []
    rhs = []
    for row, lo, hi in zip(_matrix(A), map(_q, lower), map(_q, upper), strict=True):
        constraint.extend([row, [-v for v in row]])
        rhs.extend([hi, -lo])
    return (
        _matrix(S),
        list(map(_q, r)),
        [_matrix(x) for x in D],
        _matrix(V),
        tuple(tuple(map(_q, z)) for z in bounds),
        constraint,
        rhs,
    )


def _linear_solve(matrix, rhs):
    n = len(rhs)
    a = [list(row) + [v] for row, v in zip(matrix, rhs, strict=True)]
    for j in range(n):
        pivot = next((i for i in range(j, n) if a[i][j]), None)
        if pivot is None:
            return None
        a[j], a[pivot] = a[pivot], a[j]
        p = a[j][j]
        a[j] = [v / p for v in a[j]]
        for i in range(n):
            if i != j and a[i][j]:
                scale = a[i][j]
                a[i] = [x - scale * y for x, y in zip(a[i], a[j], strict=True)]
    return tuple(row[-1] for row in a)


def _vertices(bounds, extra, rhs):
    # A bounded nonempty polyhedron has vertices, including degenerate
    # lower-dimensional singleton/face domains. Exhaust all m active rows;
    # exact arithmetic rejects singular/non-feasible intersections.
    m = len(bounds)
    A = list(extra)
    b = list(rhs)
    for i, (lo, hi) in enumerate(bounds):
        unit = [Fraction(j == i) for j in range(m)]
        A.extend([unit, [-v for v in unit]])
        b.extend([hi, -lo])
    seen = set()
    for indices in combinations(range(len(A)), m):
        t = _linear_solve([A[i] for i in indices], [b[i] for i in indices])
        if (
            t is not None
            and t not in seen
            and all(_dot(row, t) <= v for row, v in zip(A, b, strict=True))
        ):
            seen.add(t)
    return tuple(sorted(seen))


def _domain(vertices):
    return tuple(
        (min(t[j] for t in vertices), max(t[j] for t in vertices))
        for j in range(len(vertices[0]))
    )


def _project(S, r, D, V, vertices):
    n = len(S)
    if not vertices:
        return MomentProjection(
            None, None, None, None, 0, "inconsistent_calibration_constraints"
        )
    sc = np.zeros((n, n))
    E = np.zeros((n, n))
    rc = np.zeros(n)
    e = np.zeros(n)
    for i in range(n):
        values = [r[i] + _dot([v[i] for v in V], t) for t in vertices]
        output = _recenter(min(values), max(values))
        if output is None:
            return MomentProjection(
                None, None, None, None, len(vertices), "unresolved_numeric_projection"
            )
        rc[i], e[i] = output
        for j in range(i, n):
            values = [S[i][j] + _dot([d[i][j] for d in D], t) for t in vertices]
            output = _recenter(min(values), max(values))
            if output is None:
                return MomentProjection(
                    None,
                    None,
                    None,
                    None,
                    len(vertices),
                    "unresolved_numeric_projection",
                )
            sc[i, j] = sc[j, i] = output[0]
            E[i, j] = E[j, i] = output[1]
    return MomentProjection(
        sc, rc, E, e, len(vertices), "conditional_exact_polytope_projection"
    )


def _unresolved(n, reason):
    return CoefficientBounds(((None, None),) * n, ("undetermined",) * n, reason)


def project(S, r, D, V, bounds, A=None, lower=None, upper=None):
    S, r, D, V, bounds, extra, h = _parse(S, r, D, V, bounds, A, lower, upper)
    return _project(S, r, D, V, _vertices(bounds, extra, h))


def _bound(projection, n, margin, estimator):
    if projection.gram is None:
        return _unresolved(n, projection.disposition)
    return estimator(
        projection.gram,
        projection.rhs,
        projection.gram_error,
        projection.rhs_error,
        margin=margin,
    )


def baseline(S, r, D, V, bounds, A=None, lower=None, upper=None, *, margin=0.1):
    projected = project(S, r, D, V, bounds, A, lower, upper)
    return _bound(projected, len(S), margin, orthants)


def _joint(S, r, D, V, vertices, extra, h, projection, old, margin):
    n = len(S)
    m = len(D)
    if projection.gram is None or any(
        lo is None or hi is None for lo, hi in old.intervals
    ):
        return old
    sc, E = _matrix(projection.gram), _matrix(projection.gram_error)
    rc, e = list(map(_q, projection.rhs)), list(map(_q, projection.rhs_error))
    box = tuple(tuple(map(_q, interval)) for interval in old.intervals)
    A, b, extended = _relax(sc, rc, E, e, box, None, list(_directions(sc)))
    _, ds, products = _layout(E, box)
    nuisance = _domain(vertices)
    start = len(extended)
    extended = tuple(extended) + nuisance
    total = len(extended)
    A = [row + [Fraction()] * m for row in A]

    def add(entries, value):
        row = [Fraction()] * total
        for k, v in entries.items():
            row[k] += v
        A.append(row)
        b.append(value)

    def equal(entries, value):
        add(entries, value)
        add({k: -v for k, v in entries.items()}, -value)

    for k, (lo, hi) in enumerate(nuisance):
        add({start + k: Fraction(1)}, hi)
        add({start + k: Fraction(-1)}, -lo)
    for row, value in zip(extra, h, strict=True):
        add({start + k: v for k, v in enumerate(row)}, value)
    # Share the true calibrated t variables across every Gram entry and
    # RHS equation. No independent perturbation variables masquerade as
    # independently available evidence.
    for i in range(n):
        for j in range(i, n):
            coeff = {start + k: -D[k][i][j] for k in range(m)}
            if (i, j) in ds:
                coeff[ds[i, j]] = Fraction(1)
            equal(coeff, S[i][j] - sc[i][j])
        coeff = {j: sc[i][j] for j in range(n)}
        for j in range(n):
            if (i, j) in products:
                coeff[products[i, j]] = Fraction(1)
        coeff.update({start + k: -V[k][i] for k in range(m)})
        equal(coeff, r[i])
    flt = _as_float(A, b)
    if flt is None:
        return old
    a, v = flt
    feas = linprog(np.zeros(total), A_ub=a, b_ub=v, bounds=(None, None), method="highs")
    if feas.status == 2 and _infeasibility(A, b, flt, extended):
        return _unresolved(n, "inconsistent_affine_joint_region")
    if not feas.success:
        return old
    intervals = []
    statuses = []
    for j, (lo, hi) in enumerate(box):
        result = []
        for side, prior in ((-1, lo), (1, hi)):
            objective = [Fraction(side * (i == j)) for i in range(total)]
            out = linprog(
                -np.asarray(objective, dtype=float),
                A_ub=a,
                b_ub=v,
                bounds=(None, None),
                method="highs",
            )
            value = prior
            if out.success:
                candidate = _lift(A, b, -out.ineqlin.marginals, objective, extended)
                if candidate is not None:
                    value = (
                        max(prior, side * candidate)
                        if side < 0
                        else min(prior, side * candidate)
                    )
            result.append(value)
        if result[0] > result[1]:
            return old
        low, high = _outward(result[0], True), _outward(result[1], False)
        intervals.append((low, high))
        statuses.append(
            _bigrade(
                _q(low) if low is not None else None,
                _q(high) if high is not None else None,
                _q(margin),
            )
        )
    return CoefficientBounds(
        tuple(intervals),
        tuple(statuses),
        "conditional_exact_affine_joint_outer_enclosure",
    )


def joint_baseline(S, r, D, V, bounds, A=None, lower=None, upper=None, *, margin=0.1):
    S, r, D, V, bounds, extra, h = _parse(S, r, D, V, bounds, A, lower, upper)
    vertices = _vertices(bounds, extra, h)
    projection = _project(S, r, D, V, vertices)
    old = _bound(projection, len(S), margin, orthants)
    return _joint(S, r, D, V, vertices, extra, h, projection, old, margin)


def _leaf(S, r, D, V, bounds, extra, h, margin):
    vertices = _vertices(bounds, extra, h)
    if not vertices:
        return None
    domain = _domain(vertices)
    projection = _project(S, r, D, V, vertices)
    result = _bound(projection, len(S), margin, componentwise)
    return domain, result


def _union(leaves, strong, margin):
    n = len(strong.intervals)
    intervals = []
    statuses = []
    for j, (prior_lo, prior_hi) in enumerate(strong.intervals):
        endpoints = [leaf[1].intervals[j] for leaf in leaves]
        low = (
            None
            if any(x[0] is None for x in endpoints)
            else min(x[0] for x in endpoints)
        )
        high = (
            None
            if any(x[1] is None for x in endpoints)
            else max(x[1] for x in endpoints)
        )
        lo = (
            low if prior_lo is None else prior_lo if low is None else max(low, prior_lo)
        )
        hi = (
            high
            if prior_hi is None
            else prior_hi
            if high is None
            else min(high, prior_hi)
        )
        if lo is not None and hi is not None and lo > hi:
            return _unresolved(n, "inconsistent_affine_subdivision")
        intervals.append((lo, hi))
        statuses.append(
            _bigrade(
                _q(lo) if lo is not None else None,
                _q(hi) if hi is not None else None,
                _q(margin),
            )
        )
    return CoefficientBounds(
        tuple(intervals), tuple(statuses), "conditional_affine_polytope_subdivision"
    )


def identify(S, r, D, V, bounds, A=None, lower=None, upper=None, *, margin=0.1):
    """Finite deterministic refinement of a joint calibrated nuisance polytope.

    Every split is an exhaustive two-way partition; leaves with unbounded
    coefficient enclosures are kept. Only exact infeasible polytopes are
    discarded. Prior verified same-information joint bounds are retained.
    """
    S, r, D, V, bounds, extra, h = _parse(S, r, D, V, bounds, A, lower, upper)
    n = len(S)
    vertices = _vertices(bounds, extra, h)
    if not vertices:
        old = _unresolved(n, "inconsistent_calibration_constraints")
        return AffineIdentification(old.intervals, old.statuses, old.disposition, 0)
    proj = _project(S, r, D, V, vertices)
    old = _bound(proj, n, margin, orthants)
    strong = _joint(S, r, D, V, vertices, extra, h, proj, old, margin)
    if strong.disposition == "inconsistent_affine_joint_region" or proj.gram is None:
        return AffineIdentification(
            strong.intervals, strong.statuses, strong.disposition, 0
        )
    root = (_domain(vertices), _bound(proj, n, margin, componentwise))
    leaves = [root]
    impact = [
        sum((abs(x) for row in d for x in row), start=Fraction())
        + sum((abs(x) for x in v), start=Fraction())
        for d, v in zip(D, V, strict=True)
    ]
    # Bounded, deterministic branch budget. No outcome-driven threshold tuning.
    while len(leaves) < 16:
        candidates = []
        for i, (domain, result) in enumerate(leaves):
            widths = [
                (hi - lo) * imp for (lo, hi), imp in zip(domain, impact, strict=True)
            ]
            k = max(range(len(widths)), key=lambda j: widths[j])
            if widths[k] > 0:
                unbounded = sum(a is None or b is None for a, b in result.intervals)
                unresolved = sum(s == "undetermined" for s in result.statuses)
                candidates.append(((unbounded, unresolved, widths[k], -i), i, k))
        if not candidates:
            break
        _, i, k = max(candidates)
        domain, result = leaves[i]
        lo, hi = domain[k]
        mid = (lo + hi) / 2
        if mid in (lo, hi):
            break
        children = []
        for limits in ((lo, mid), (mid, hi)):
            child = list(domain)
            child[k] = limits
            item = _leaf(S, r, D, V, tuple(child), extra, h, margin)
            if item is not None:
                children.append(item)
        if not children:
            # A bounded feasible parent cannot have two empty exact children.
            # Fail closed rather than manufacture an empty identified set.
            return AffineIdentification(
                ((None, None),) * n,
                ("undetermined",) * n,
                "unresolved_partition_inconsistency",
                len(leaves),
            )
        if len(children) == 1 and children[0][0] == domain:
            break
        leaves[i : i + 1] = children
    final = _union(leaves, strong, margin)
    return AffineIdentification(
        final.intervals, final.statuses, final.disposition, len(leaves)
    )
