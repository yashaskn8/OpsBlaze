"""One physically meaningful calibrated scalar contrast, no free coordinates.

An admitted rhs contrast measures E[Y * (a'X)] = a'(r+v).
An admitted Gram variance measures E[(a'X)^2] = a'(S+D)a.
These are single synchronized projected scalar moment observations. Claims of
equal acquisition cost, actual availability and bounded calibration are
external assumptions, not verified by this research function. The joint
symmetric moment relaxation consumes only the observed scalar interval.
"""

from dataclasses import dataclass
from fractions import Fraction
from math import inf, isfinite

import numpy as np
from scipy.optimize import linprog

from scripts.genesis21_moment_bounds import (
    CoefficientBounds,
    _dot,
    _matrix,
    _outward,
    _q,
)
from scripts.genesis21_moment_scope import (
    CalibratedMomentDeclaration,
    _valid_declaration,
)
from scripts.genesis22_orthant_bounds import (
    _as_float,
    _bigrade,
    _infeasibility,
    _lift,
    identify as orthants,
)
from scripts.genesis24_ambiguity_witness import find_witnesses
from scripts.genesis24_joint_moment_bounds import _directions, _layout, _relax
from scripts.genesis25_witness_acquisition import (
    Measurement,
    Plan,
    Prospect,
    _arrays,
    _assess_update,
    _update,
    _utility,
)


@dataclass(frozen=True)
class ContrastProbe:
    identity: str
    kind: str
    weights: tuple[float, ...]
    radius: float
    cost: int
    provenance: str


def _valid_probe(p, n, budget):
    return (
        isinstance(p, ContrastProbe)
        and isinstance(p.identity, str)
        and p.identity.strip()
        and isinstance(p.provenance, str)
        and p.provenance.strip()
        and p.kind in ("rhs_contrast", "gram_variance")
        and isinstance(p.weights, tuple)
        and len(p.weights) == n
        and all(type(x) in (int, float) and isfinite(x) for x in p.weights)
        and 0 < sum((abs(_q(x)) for x in p.weights), start=Fraction()) <= 1
        and type(p.radius) in (int, float)
        and isfinite(p.radius)
        and p.radius >= 0
        and type(p.cost) is int
        and 0 < p.cost <= budget
    )


def _projection(gram, rhs, gram_error, rhs_error, probe):
    a = list(map(_q, probe.weights))
    if probe.kind == "rhs_contrast":
        return _dot(a, rhs), _dot(list(map(abs, a)), rhs_error)
    center = _dot(a, [_dot(row, a) for row in gram])
    aa = list(map(abs, a))
    error = _dot(aa, [_dot(row, aa) for row in gram_error])
    return center, error


def _coordinate(probe):
    w = list(map(_q, probe.weights))
    nz = [(j, x) for j, x in enumerate(w) if x]
    if len(nz) != 1 or abs(nz[0][1]) != 1:
        return None
    j, value = nz[0]
    if probe.kind == "rhs_contrast":
        return Measurement(
            probe.identity, "rhs", j, None, probe.radius, probe.cost, probe.provenance
        ), value
    return Measurement(
        probe.identity, "gram", j, j, probe.radius, probe.cost, probe.provenance
    ), Fraction(1)


def _assess(S0, r0, E0, e0, base, probe, observation_low, observation_high, margin):
    S, E = _matrix(S0), _matrix(E0)
    r, e = list(map(_q, r0)), list(map(_q, e0))
    n = len(S)

    def unknown(reason):
        return CoefficientBounds(((None, None),) * n, ("undetermined",) * n, reason)

    center, error = _projection(S, r, E, e, probe)
    radius = _q(probe.radius)
    lo = max(center - error, observation_low - radius)
    hi = min(center + error, observation_high + radius)
    if lo > hi:
        return unknown("inconsistent_contrast_measurement")
    coordinate = _coordinate(probe)
    if coordinate is not None:
        p, sign = coordinate
        a, b = sorted([observation_low * sign, observation_high * sign])
        base = _assess_update(base, _update(S0, r0, E0, e0, p, a, b), margin)
        if base.disposition.startswith("inconsistent"):
            return base
    if any(a is None or b is None for a, b in base.intervals):
        return base
    box = tuple(tuple(map(_q, interval)) for interval in base.intervals)
    directions = list(_directions(S))
    A, b, extended = _relax(S, r, E, e, box, None, directions)
    _, ds, products = _layout(E, box)
    a = list(map(_q, probe.weights))
    coeff = [Fraction()] * len(extended)
    const = Fraction()
    if probe.kind == "rhs_contrast":
        # The same scalar functional of exact row equations, not n revealed
        # RHS components. Products remain verified outer variables.
        for j, column in enumerate(zip(*S, strict=True)):
            coeff[j] = _dot(a, column)
        for (i, j), index in products.items():
            coeff[index] = a[i]
    else:
        const = _dot(a, [_dot(row, a) for row in S])
        for (i, j), index in ds.items():
            coeff[index] = a[i] * a[j] * (1 if i == j else 2)
    A.extend([coeff, [-v for v in coeff]])
    b.extend([hi - const, const - lo])
    flt = _as_float(A, b)
    if flt is None:
        return base
    mat, bvec = flt
    dim = len(extended)
    possible = linprog(
        np.zeros(dim), A_ub=mat, b_ub=bvec, bounds=(None, None), method="highs"
    )
    if possible.status == 2 and _infeasibility(A, b, flt, extended):
        return unknown("inconsistent_contrast_region")
    if not possible.success:
        return base
    intervals = []
    statuses = []
    for j, (oldlo, oldhi) in enumerate(box):
        limits = []
        for side, prior in ((-1, oldlo), (1, oldhi)):
            target = [Fraction(side * (i == j)) for i in range(dim)]
            result = linprog(
                -np.asarray(target, dtype=float),
                A_ub=mat,
                b_ub=bvec,
                bounds=(None, None),
                method="highs",
            )
            candidate = prior
            if result.success:
                bound = _lift(A, b, -result.ineqlin.marginals, target, extended)
                if bound is not None:
                    v = side * bound
                    candidate = max(prior, v) if side < 0 else min(prior, v)
            limits.append(candidate)
        if limits[0] > limits[1]:
            return base
        lower = _outward(limits[0], True)
        upper = _outward(limits[1], False)
        intervals.append((lower, upper))
        statuses.append(
            _bigrade(
                _q(lower) if lower is not None else None,
                _q(upper) if upper is not None else None,
                _q(margin),
            )
        )
    return CoefficientBounds(
        tuple(intervals), tuple(statuses), "conditional_calibrated_scalar_projection"
    )


def assess_contrast(gram, rhs, gram_error, rhs_error, probe, value, *, margin=0.1):
    """Compute a verified conditional enclosure after one actual scalar read."""
    S, r, E, e = _arrays(gram, rhs, gram_error, rhs_error)
    if not _valid_probe(probe, len(S), 2**53):
        raise ValueError("admissible projected scalar measurement required")
    if type(value) is bool or not isfinite(value):
        return CoefficientBounds(
            ((None, None),) * len(S),
            ("undetermined",) * len(S),
            "invalid_contrast_measurement",
        )
    base = orthants(S, r, E, e, margin=margin)
    q = _q(value)
    return _assess(S, r, E, e, base, probe, q, q, margin)


def _world_value(S, r, probe, world):
    D = [[Fraction(v) for v in row] for row in world.gram_perturbation]
    v = list(map(Fraction, world.rhs_perturbation))
    G = [
        [a + b for a, b in zip(row, delta, strict=True)]
        for row, delta in zip(S, D, strict=True)
    ]
    y = [a + b for a, b in zip(r, v, strict=True)]
    a = list(map(_q, probe.weights))
    return (
        _dot(a, y)
        if probe.kind == "rhs_contrast"
        else _dot(a, [_dot(row, a) for row in G])
    )


def _bins(S, r, E, e, probe, witnesses):
    center, error = _projection(S, r, E, e, probe)
    radius = _q(probe.radius)
    minimum = center - error - radius
    maximum = center + error + radius
    edges = {minimum + (maximum - minimum) * Fraction(i, 4) for i in range(5)}
    pairs = []
    for proof in witnesses:
        u = _world_value(S, r, probe, proof.lower_world)
        v = _world_value(S, r, probe, proof.higher_world)
        pairs.append((abs(u - v), proof.coordinate, min(u, v), max(u, v)))
    separated = sum(gap > 2 * radius for gap, _, _, _ in pairs)
    extra = []
    for _, _, u, v in sorted(pairs, key=lambda item: (-item[0], item[1])):
        for z in (u - radius, u + radius, v - radius, v + radius):
            if minimum < z < maximum and z not in edges and z not in extra:
                extra.append(z)
                if len(extra) == 8:
                    break
        if len(extra) == 8:
            break
    grid = sorted(edges.union(extra))
    return (
        list(zip(grid[:-1], grid[1:], strict=True))
        if len(grid) > 1
        else [(grid[0], grid[0])]
    ), separated


def _plan(
    gram,
    rhs,
    gram_error,
    rhs_error,
    menu,
    *,
    declaration,
    targets,
    budget,
    margin,
    witness_guided,
):
    S0, r0, E0, e0 = _arrays(gram, rhs, gram_error, rhs_error)
    n = len(S0)
    if n > 4 or len(menu) > 8:
        return Plan(None, (), len(targets), "planning_resource_limit")
    if (
        type(budget) is not int
        or budget < 0
        or not isinstance(targets, tuple)
        or not targets
        or len(set(targets)) != len(targets)
        or any(type(j) is not int or not 0 <= j < n for j in targets)
    ):
        raise ValueError("bounded budget and unique coordinate targets required")
    if not isinstance(
        declaration, CalibratedMomentDeclaration
    ) or not _valid_declaration(declaration, n):
        return Plan(None, (), len(targets), "unresolved_calibration_declaration")
    base = orthants(S0, r0, E0, e0, margin=margin)
    unresolved = {j for j in targets if base.statuses[j] == "undetermined"}
    if not unresolved:
        return Plan(None, (), 0, "already_decisive")
    choices = [p for p in menu if _valid_probe(p, n, budget)]
    if len({p.identity for p in choices}) != len(choices):
        raise ValueError("measurement identities must be unique")
    witnesses = ()
    if witness_guided:
        proofs = find_witnesses(S0, r0, E0, e0, margin=margin)
        witnesses = tuple(w for w in proofs.ambiguous if w.coordinate in unresolved)
    S, E = _matrix(S0), _matrix(E0)
    r, e = list(map(_q, r0)), list(map(_q, e0))
    options = []
    for probe in sorted(choices, key=lambda p: p.identity):
        bins, sep = _bins(S, r, E, e, probe, witnesses)
        worst = 0
        width = 0.0
        for lo, hi in bins:
            result = _assess(S0, r0, E0, e0, base, probe, lo, hi, margin)
            u, w = _utility(result, targets)
            worst = max(worst, u)
            width = max(width, w)
        options.append(
            Prospect(
                probe.identity,
                worst,
                sep,
                width if isfinite(width) else None,
                len(bins),
                probe.cost,
            )
        )
    if not options:
        return Plan(None, (), len(unresolved), "no_admitted_affordable_measurement")

    def key(p):
        return (
            p.worst_unresolved,
            -p.separated_world_pairs,
            p.worst_width if p.worst_width is not None else inf,
            p.cost,
            p.identity,
        )

    selected = min(options, key=key)
    return Plan(
        selected.identity,
        tuple(options),
        len(unresolved),
        "conditional_prospective_contrast_choice",
    )


def choose_contrast(
    gram, rhs, gram_error, rhs_error, menu, *, declaration, targets, budget, margin=0.1
):
    return _plan(
        gram,
        rhs,
        gram_error,
        rhs_error,
        menu,
        declaration=declaration,
        targets=targets,
        budget=budget,
        margin=margin,
        witness_guided=True,
    )


def choose_contrast_grid(
    gram, rhs, gram_error, rhs_error, menu, *, declaration, targets, budget, margin=0.1
):
    return _plan(
        gram,
        rhs,
        gram_error,
        rhs_error,
        menu,
        declaration=declaration,
        targets=targets,
        budget=budget,
        margin=margin,
        witness_guided=False,
    )
