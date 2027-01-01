"""Select one calibrated moment measurement using feasible conflicting worlds.

No data collection, action, actual calibration or causal certificate is
implied. Each prospective observation is an actual Gram/RHS moment plus a
declared absolute-error radius. The planner cannot see its returned value.
Finite outcome-bin covers include every possible measurement value; witness
breakpoints refine the cover rather than optimize on known answers.
"""

from dataclasses import dataclass
from fractions import Fraction
from math import inf, isfinite, nextafter

import numpy as np

from scripts.genesis21_moment_bounds import CoefficientBounds, _outward, _q
from scripts.genesis21_moment_scope import (
    CalibratedMomentDeclaration,
    _valid_declaration,
)
from scripts.genesis22_orthant_bounds import _bigrade, identify as orthants
from scripts.genesis24_ambiguity_witness import find_witnesses


@dataclass(frozen=True)
class Measurement:
    identity: str
    kind: str
    i: int
    j: int | None
    radius: float
    cost: int
    provenance: str


@dataclass(frozen=True)
class MeasurementUpdate:
    gram: np.ndarray | None
    rhs: np.ndarray | None
    gram_error: np.ndarray | None
    rhs_error: np.ndarray | None
    disposition: str
    certified: bool = False


@dataclass(frozen=True)
class Prospect:
    identity: str
    worst_unresolved: int
    separated_world_pairs: int
    worst_width: float | None
    bins: int
    cost: int


@dataclass(frozen=True)
class Plan:
    selected: str | None
    prospects: tuple[Prospect, ...]
    current_unresolved: int
    disposition: str
    certified: bool = False


def _valid_probe(probe, n, budget):
    return (
        isinstance(probe, Measurement)
        and isinstance(probe.identity, str)
        and probe.identity.strip()
        and isinstance(probe.provenance, str)
        and probe.provenance.strip()
        and type(probe.i) is int
        and 0 <= probe.i < n
        and (
            (probe.kind == "rhs" and probe.j is None)
            or (
                probe.kind == "gram" and type(probe.j) is int and probe.i <= probe.j < n
            )
        )
        and type(probe.radius) in (int, float)
        and isfinite(probe.radius)
        and probe.radius >= 0
        and type(probe.cost) is int
        and 0 < probe.cost <= budget
    )


def _moment(S, r, E, e, probe):
    if probe.kind == "rhs":
        return _q(r[probe.i]), _q(e[probe.i])
    return _q(S[probe.i, probe.j]), _q(E[probe.i, probe.j])


def _recenter(lo, hi):
    # Exact intersection followed by an outward representable binary interval.
    # Center rounding is accounted for explicitly in the manufactured radius.
    try:
        center = float((lo + hi) / 2)
    except OverflowError:
        return None
    if not isfinite(center):
        return None
    need = max(_q(center) - lo, hi - _q(center))
    radius = _outward(need, False)
    if radius is None:
        return None
    if _q(radius) < need:
        radius = nextafter(radius, inf)
    if not isfinite(radius):
        return None
    return center, radius


def _update(S, r, E, e, probe, start, stop):
    center, error = _moment(S, r, E, e, probe)
    radius = _q(probe.radius)
    lo = max(center - error, start - radius)
    hi = min(center + error, stop + radius)
    if lo > hi:
        return MeasurementUpdate(None, None, None, None, "inconsistent_measurement")
    narrowed = _recenter(lo, hi)
    if narrowed is None:
        return MeasurementUpdate(None, None, None, None, "unresolved_numeric_interval")
    a, b, c, d = (x.copy() for x in (S, r, E, e))
    center, error = narrowed
    if probe.kind == "rhs":
        b[probe.i] = center
        d[probe.i] = error
    else:
        i, j = probe.i, probe.j
        a[i, j] = a[j, i] = center
        c[i, j] = c[j, i] = error
    return MeasurementUpdate(a, b, c, d, "conditional_intersection")


def _arrays(gram, rhs, gram_error, rhs_error):
    S, r, E, e = (
        np.asarray(v, dtype=float) for v in (gram, rhs, gram_error, rhs_error)
    )
    if (
        S.ndim != 2
        or S.shape[0] != S.shape[1]
        or not 1 <= len(S) <= 6
        or r.shape != (len(S),)
        or E.shape != S.shape
        or e.shape != r.shape
    ):
        raise ValueError(
            "bounded square moment arrays with matching uncertainty dimensions required"
        )
    if (
        not all(np.isfinite(z).all() for z in (S, r, E, e))
        or np.any(E < 0)
        or np.any(e < 0)
        or not np.array_equal(S, S.T)
        or not np.array_equal(E, E.T)
    ):
        raise ValueError(
            "finite symmetric Gram, matching symmetric nonnegative budgets required"
        )
    return S, r, E, e


def apply_measurement(gram, rhs, gram_error, rhs_error, probe, value):
    """Intersect one actual independently justified calibrated observation.

    Does not authenticate the supplied measurement/provenance. If evidence
    contradicts the previous region, withhold rather than claim a cause.
    """
    S, r, E, e = _arrays(gram, rhs, gram_error, rhs_error)
    if not _valid_probe(probe, len(S), 2**53):
        raise ValueError("bounded declared calibrated measurement required")
    if type(value) is bool or not isfinite(value):
        return MeasurementUpdate(None, None, None, None, "invalid_measurement_value")
    actual = _q(value)
    return _update(S, r, E, e, probe, actual, actual)


def _assess_update(base, updated, margin):
    n = len(base.intervals)
    if updated.gram is None:
        return CoefficientBounds(
            ((None, None),) * n, ("undetermined",) * n, updated.disposition
        )
    new = orthants(
        updated.gram, updated.rhs, updated.gram_error, updated.rhs_error, margin=margin
    )
    if new.disposition == "inconsistent_declared_region":
        return CoefficientBounds(
            ((None, None),) * n, ("undetermined",) * n, "inconsistent_measured_region"
        )
    result = []
    statuses = []
    for (a, b), (c, d) in zip(base.intervals, new.intervals, strict=True):
        lo = c if a is None else a if c is None else max(a, c)
        hi = d if b is None else b if d is None else min(b, d)
        if lo is not None and hi is not None and lo > hi:
            return CoefficientBounds(
                ((None, None),) * n,
                ("undetermined",) * n,
                "inconsistent_measured_region",
            )
        result.append((lo, hi))
        statuses.append(
            _bigrade(
                _q(lo) if lo is not None else None,
                _q(hi) if hi is not None else None,
                _q(margin),
            )
        )
    return CoefficientBounds(
        tuple(result), tuple(statuses), "conditional_calibrated_measurement"
    )


def assess_measurement(gram, rhs, gram_error, rhs_error, probe, value, *, margin=0.1):
    """Same final verified orthant assessment for every acquisition strategy."""
    base = orthants(gram, rhs, gram_error, rhs_error, margin=margin)
    updated = apply_measurement(gram, rhs, gram_error, rhs_error, probe, value)
    return _assess_update(base, updated, margin)


def _world_moment(S, r, probe, world):
    if probe.kind == "rhs":
        return _q(r[probe.i]) + Fraction(world.rhs_perturbation[probe.i])
    return _q(S[probe.i, probe.j]) + Fraction(world.gram_perturbation[probe.i][probe.j])


def _bins(S, r, E, e, probe, witnesses):
    center, error = _moment(S, r, E, e, probe)
    radius = _q(probe.radius)
    minimum = center - error - radius
    maximum = center + error + radius
    edges = {minimum + (maximum - minimum) * Fraction(i, 4) for i in range(5)}
    pairs = []
    for proof in witnesses:
        u = _world_moment(S, r, probe, proof.lower_world)
        v = _world_moment(S, r, probe, proof.higher_world)
        pairs.append((abs(u - v), proof.coordinate, min(u, v), max(u, v)))
    separated = sum(gap > 2 * radius for gap, _, _, _ in pairs)
    # Finite, deterministic witness interval endpoints refine the entire
    # measurement range. No future outcome value is accessed in planning.
    extra = []
    for _, _, u, v in sorted(pairs, key=lambda p: (-p[0], p[1])):
        for q in (u - radius, u + radius, v - radius, v + radius):
            if minimum < q < maximum and q not in edges and q not in extra:
                extra.append(q)
                if len(extra) == 8:
                    break
        if len(extra) == 8:
            break
    edges.update(extra)
    grid = sorted(edges)
    return (
        list(zip(grid[:-1], grid[1:], strict=True))
        if len(grid) > 1
        else [(grid[0], grid[0])]
    ), separated


def _utility(result, targets):
    undecided = sum(result.statuses[j] == "undetermined" for j in targets)
    widths = [
        hi - lo if lo is not None and hi is not None else inf
        for j in targets
        for lo, hi in (result.intervals[j],)
    ]
    return undecided, max(widths)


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
    use_witnesses,
):
    S, r, E, e = _arrays(gram, rhs, gram_error, rhs_error)
    n = len(S)
    if (
        type(budget) is not int
        or budget < 0
        or not isinstance(targets, tuple)
        or not targets
        or len(set(targets)) != len(targets)
        or any(type(j) is not int or not 0 <= j < n for j in targets)
    ):
        raise ValueError(
            "bounded integer budget and unique target coordinates required"
        )
    if n > 4 or len(menu) > 8:
        return Plan(None, (), len(targets), "planning_resource_limit")
    if not isinstance(
        declaration, CalibratedMomentDeclaration
    ) or not _valid_declaration(declaration, n):
        return Plan(None, (), len(targets), "unresolved_calibration_declaration")
    base = orthants(S, r, E, e, margin=margin)
    unknown = {j for j in targets if base.statuses[j] == "undetermined"}
    if not unknown:
        return Plan(None, (), 0, "already_decisive")
    candidates = [p for p in menu if _valid_probe(p, n, budget)]
    if len({p.identity for p in candidates}) != len(candidates):
        raise ValueError("measurement identities must be unique")
    witnesses = ()
    if use_witnesses:
        proofs = find_witnesses(S, r, E, e, margin=margin)
        witnesses = tuple(w for w in proofs.ambiguous if w.coordinate in unknown)
    options = []
    for probe in sorted(candidates, key=lambda p: p.identity):
        bins, separated = _bins(S, r, E, e, probe, witnesses)
        worst_n = 0
        worst_w = 0.0
        for lo, hi in bins:
            update = _update(S, r, E, e, probe, lo, hi)
            out = _assess_update(base, update, margin)
            undecided, width = _utility(out, targets)
            worst_n = max(worst_n, undecided)
            worst_w = max(worst_w, width)
        options.append(
            Prospect(
                probe.identity,
                worst_n,
                separated,
                worst_w if isfinite(worst_w) else None,
                len(bins),
                probe.cost,
            )
        )
    if not options:
        return Plan(None, (), len(unknown), "no_admitted_affordable_measurement")

    def key(p):
        return (
            p.worst_unresolved,
            -p.separated_world_pairs,
            p.worst_width if p.worst_width is not None else inf,
            p.cost,
            p.identity,
        )

    best = min(options, key=key)
    return Plan(
        best.identity,
        tuple(options),
        len(unknown),
        "conditional_prospective_measurement_choice",
    )


def choose(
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
        use_witnesses=True,
    )


def choose_grid(
    gram, rhs, gram_error, rhs_error, menu, *, declaration, targets, budget, margin=0.1
):
    """Strong fixed four-bin same-information outcome-minimax comparator."""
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
        use_witnesses=False,
    )
