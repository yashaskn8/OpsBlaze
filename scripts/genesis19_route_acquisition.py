"""Offline first-read recommendation for W3's complete resource-support enumerator.

All arrays are bound to one fixed path basis, calibrated interval unit, and acquisition
epoch by the caller. No tenant session, persistent cache, access authority, or I/O.
Never combine successive marginal outcome sets into a final origin claim: append all
actual observed intervals and refit W3's joint shared-strength/shared-drift model.
"""

from dataclasses import dataclass
from .genesis19_acquisition import Probe, Decision, plan
from .genesis19_enterprise_route import bounded_route_origins


@dataclass(frozen=True)
class PathRead:
    key: str
    cost: int
    path: tuple[int, ...]
    cuts: tuple[int, ...]  # end points of contiguous integer bins; final bin extends to max possible


@dataclass(frozen=True)
class RouteChoice:
    status: str
    feasible: tuple[tuple[int, ...], ...]
    probes: tuple[Probe, ...]
    recommendation: Decision | None


def choose_path(routes, lower, upper, choices: tuple[PathRead, ...], *,
                minimum_effect: int, maximum_effect: int, max_faults: int, intercept_limit: int,
                measurement_error: int, hypothesis_budget: int, reads: int, budget: int,
                basis: str, menu_basis: str, additional_outages: int = 0) -> RouteChoice:
    """Recommend without reading. A bin is feasible iff some jointly feasible support
    parameters predict an observation there (or within the bounded integer error).
    Keys anchor an externally established basis; equal strings do not authenticate it.
    """
    if not isinstance(basis, str) or not basis.strip() or basis != menu_basis:
        raise ValueError("record and proposed read need the same verified measurement basis")
    if type(measurement_error) is not int or not 0 <= measurement_error <= 64:
        raise ValueError("invalid measurement error")
    if not isinstance(choices, tuple) or len(choices) > 8:
        raise ValueError("bounded menu only")
    if len(routes) >= 256:
        raise ValueError("reserve a row for each prospective single-read test")
    opts = dict(minimum_effect=minimum_effect, maximum_effect=maximum_effect,
                max_faults=max_faults, intercept_limit=intercept_limit, hypothesis_budget=hypothesis_budget)
    enumeration = bounded_route_origins(routes, lower, upper, **opts)
    if enumeration.status != "complete":
        return RouteChoice(enumeration.status, (), (), None)
    feasible = enumeration.possible_supports
    if len(feasible) > 24:
        return RouteChoice("planning_profile_too_large", feasible, (), None)
    lo = -measurement_error
    hi = intercept_limit + min(max_faults, len(routes[0])) * maximum_effect + measurement_error
    proposals = []
    for p in choices:
        if not isinstance(p, PathRead) or not isinstance(p.cuts, tuple) or len(p.cuts) > 7:
            raise ValueError("expected 1..8 contiguous outcome bins")
        if any(type(c) is not int or not lo <= c < hi for c in p.cuts) or any(
            a >= b for a, b in zip(p.cuts, p.cuts[1:])
        ):
            raise ValueError("outcome cuts must be ordered and inside possible observations")
        answers = {s: set() for s in feasible}
        for low, high in zip((lo, *(c + 1 for c in p.cuts)), (*p.cuts, hi), strict=True):
            joint = bounded_route_origins(
                (*routes, p.path), (*lower, low - measurement_error),
                (*upper, high + measurement_error), **opts
            )
            if joint.status == "incomplete":
                return RouteChoice("incomplete", (), (), None)
            for s in joint.possible_supports:
                answers[s].add(f"{low}:{high}")
        if not all(answers.values()):
            return RouteChoice("unrepresented_outcome", (), (), None)
        proposals.append(Probe(p.key, p.cost, tuple(frozenset(answers[s]) for s in feasible)))
    observed_menu = tuple(proposals)
    rec = plan(tuple(str(s) for s in feasible), observed_menu, reads=reads, budget=budget,
               additional_outages=additional_outages)
    return RouteChoice("model_conditional", feasible, observed_menu, rec)
