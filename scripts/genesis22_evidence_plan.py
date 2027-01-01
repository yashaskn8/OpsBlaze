"""Prospective calibrated evidence-package selection, never action execution."""

from dataclasses import dataclass
from math import inf

import numpy as np

from scripts.genesis21_moment_scope import (
    CalibratedMomentDeclaration,
    _valid_declaration,
)
from scripts.genesis22_orthant_bounds import identify


@dataclass(frozen=True)
class ProspectivePackage:
    identity: str
    provenance: str
    cost: int
    gram_error: np.ndarray
    rhs_error: np.ndarray


@dataclass(frozen=True)
class Plan:
    current: tuple[tuple[float | None, float | None], ...]
    selected: str | None
    projected: tuple[tuple[float | None, float | None], ...]
    considered: tuple[tuple[str, tuple[int, int, float | None], int], ...]
    status: str
    certified: bool = False


def utility(bounds, targets, margin):
    """Lexicographic unresolved count, undecided count, worst target width."""
    n_unbounded = n_undecided = 0
    widths = []
    for j in targets:
        lo, hi = bounds[j]
        n_unbounded += int(lo is None or hi is None)
        statuses = (
            lo is not None and lo > margin,
            hi is not None and hi < -margin,
            lo is not None and hi is not None and lo >= -margin and hi <= margin,
        )
        n_undecided += int(not any(statuses))
        widths.append(hi - lo if lo is not None and hi is not None else inf)
    return n_unbounded, n_undecided, max(widths)


def plan(
    S,
    r,
    E,
    e,
    *,
    declaration,
    packages,
    targets,
    budget,
    margin=0.1,
    structural=None,
    structural_provenance=None,
):
    """Evaluate explicitly declared same-center tighter budgets only.

    Package costs are caller-defined units; all prospective bounds must refer
    to the same moment center and target coefficient coordinates. These are
    neither actual independently verified future measurement precision nor
    an authorization to acquire evidence. Never compose two packages or
    assume an unprovided cross-package calibration.
    """
    n = len(S)
    if not 1 <= n <= 8:
        raise ValueError("planning supports up to eight coefficient coordinates")
    absent = ((None, None),) * n

    def refuse(status):
        return Plan(absent, None, absent, (), status)

    if not isinstance(
        declaration, CalibratedMomentDeclaration
    ) or not _valid_declaration(declaration, n):
        return refuse("unresolved_calibration")
    if structural is not None and (
        not isinstance(structural_provenance, str) or not structural_provenance.strip()
    ):
        return refuse("unresolved_structural_provenance")
    if E is None or e is None:
        return refuse("missing_uncertainty_budget")
    if (
        type(budget) is not int
        or budget < 0
        or not isinstance(targets, tuple)
        or not targets
        or len(set(targets)) != len(targets)
        or any(type(j) is not int or not 0 <= j < n for j in targets)
    ):
        raise ValueError("require finite budget and unique target indices")
    if (
        len(packages) > 16
        or any(not isinstance(p, ProspectivePackage) for p in packages)
        or len({p.identity for p in packages}) != len(packages)
    ):
        raise ValueError("require up to 16 unique prospective packages")
    E, e = np.asarray(E, dtype=float), np.asarray(e, dtype=float)
    base = identify(S, r, E, e, margin=margin, constraints=structural)
    value = utility(base.intervals, targets, margin)
    best = None
    seen = []
    for package in sorted(packages, key=lambda p: p.identity):
        if (
            type(package.cost) is not int
            or package.cost <= 0
            or package.cost > budget
            or not isinstance(package.identity, str)
            or not package.identity.strip()
            or not isinstance(package.provenance, str)
            or not package.provenance.strip()
        ):
            continue
        G, h = (
            np.asarray(z, dtype=float) for z in (package.gram_error, package.rhs_error)
        )
        if (
            G.shape != E.shape
            or h.shape != e.shape
            or not np.isfinite(G).all()
            or not np.isfinite(h).all()
            or np.any(G < 0)
            or np.any(h < 0)
            or np.any(G > E)
            or np.any(h > e)
            or not np.array_equal(G, G.T)
        ):
            continue
        out = identify(S, r, G, h, margin=margin, constraints=structural)
        current = utility(out.intervals, targets, margin)
        seen.append(
            (
                package.identity,
                (*current[:2], None if current[2] == inf else current[2]),
                package.cost,
            )
        )
        key = (*current, package.cost, package.identity)
        if current < value and (best is None or key < best[0]):
            best = (key, package.identity, out.intervals)
    if best is None:
        return Plan(
            base.intervals,
            None,
            base.intervals,
            tuple(seen),
            "no_demonstrated_projected_gain",
        )
    return Plan(
        base.intervals, best[1], best[2], tuple(seen), "conditional_prospective_gain"
    )
