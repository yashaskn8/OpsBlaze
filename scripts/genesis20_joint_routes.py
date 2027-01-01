"""Bounded joint lookahead for offline planning. Never identifies a cause by itself."""
from bisect import bisect_left
from dataclasses import dataclass
from functools import lru_cache
from itertools import product

from .genesis19_enterprise_route import bounded_route_origins
from .genesis19_route_acquisition import PathRead


@dataclass(frozen=True)
class JointChoice:
    status: str
    feasible: tuple[tuple[int, ...], ...]
    next_probe: str | None = None
    worst_labels: int | None = None


def choose_joint_path(routes, lower, upper, choices, *, minimum_effect, maximum_effect,
                      max_faults, intercept_limit, measurement_error, hypothesis_budget,
                      reads, budget, basis, menu_basis, additional_outages=0):
    """Minimax ambiguity across additive integer worlds with a single persistent drift
    and strength vector. Quotient worlds by label and complete possible-bin vector;
    retain per-read bounded errors (not an assumed shared noise source). Uniform
    branch-average ambiguity is only a tie convention, never a probability claim.
    """
    if type(basis) is not str or not basis.strip() or basis != menu_basis:
        raise ValueError("unmatched measurement basis")
    if any(type(v) is not int for v in (measurement_error, reads, budget, additional_outages)):
        raise ValueError("integer limits required")
    if not (0 <= measurement_error <= 64 and 0 <= reads <= 8 and budget >= 0 and 0 <= additional_outages <= 8):
        raise ValueError("unsupported search budget")
    if not isinstance(choices, tuple) or len(choices) > 8:
        raise ValueError("bounded probe menu required")
    options = dict(minimum_effect=minimum_effect, maximum_effect=maximum_effect,
                   max_faults=max_faults, intercept_limit=intercept_limit, hypothesis_budget=hypothesis_budget)
    result = bounded_route_origins(routes, lower, upper, **options)
    if result.status != "complete":
        return JointChoice(result.status, ())
    supports = result.possible_supports
    n = len(routes[0])
    span = intercept_limit + min(max_faults, n) * maximum_effect
    keys = set()
    for p in choices:
        if (not isinstance(p, PathRead) or not isinstance(p.key, str) or not p.key.strip()
                or len(p.key) > 256 or p.key in keys or type(p.cost) is not int or p.cost < 1
                or type(p.path) is not tuple or len(p.path) != n
                or any(type(x) is not int or x not in (0, 1) for x in p.path)
                or type(p.cuts) is not tuple or len(p.cuts) > 7
                or any(type(c) is not int or not -measurement_error <= c < span + measurement_error for c in p.cuts)
                or any(a >= b for a, b in zip(p.cuts, p.cuts[1:]))):
            raise ValueError("invalid probe specification")
        keys.add(p.key)
    if len(supports) == 1 or not reads or not choices:
        return JointChoice("model_conditional", supports, None, len(supports))
    # Bound preprocessing as well as search; incomplete is not proof.
    assignments = sum((intercept_limit + 1) * (maximum_effect - minimum_effect + 1)**len(s) for s in supports)
    if assignments * (len(routes) + len(choices)) > 2_000_000:
        return JointChoice("planning_profile_too_large", supports)
    labels = []
    masks = [[0] * (len(p.cuts) + 1) for p in choices]
    all_worlds = 0
    for support in supports:
        signatures = set()
        for strengths in product(range(minimum_effect, maximum_effect + 1), repeat=len(support)):
            def effect(path, support=support, strengths=strengths):
                return sum(path[j] * a for j, a in zip(support, strengths, strict=True))
            shifts = tuple(effect(r) for r in routes)
            left = max(0, max(lo - v for lo, v in zip(lower, shifts, strict=True)))
            right = min(intercept_limit, min(hi - v for hi, v in zip(upper, shifts, strict=True)))
            projected = tuple(effect(p.path) for p in choices)
            for drift in range(left, right + 1):
                signatures.add(tuple((bisect_left(p.cuts, drift + v - measurement_error),
                                      bisect_left(p.cuts, drift + v + measurement_error))
                                     for p, v in zip(choices, projected, strict=True)))
        if not signatures:
            raise ArithmeticError("feasibility solvers disagree")
        labelmask = 0
        for signature in sorted(signatures):
            b = all_worlds + 1
            labelmask |= b
            all_worlds |= b
            for row, (a, z) in zip(masks, signature, strict=True):
                for idx in range(a, z + 1):
                    row[idx] |= b
        labels.append(labelmask)

    class Limit(Exception):
        pass

    visits = 0

    @lru_cache(None)
    def solve(world, menu, left, money, outages):
        nonlocal visits
        visits += 1
        if visits > 12000:
            raise Limit
        ambiguity = sum(bool(world & label) for label in labels)
        best = (ambiguity, float(ambiguity), 0, "")
        if ambiguity < 2 or not left:
            return best
        for i, p in enumerate(choices):
            bit = 1 << i
            if not menu & bit or p.cost > money:
                continue
            parts = [world & mask for mask in masks[i] if world & mask]
            if all(w == world for w in parts):
                continue
            after = [solve(w, menu ^ bit, left - 1, money - p.cost, outages) for w in parts]
            if outages:
                after.append(solve(world, menu ^ bit, left - 1, money - p.cost, outages - 1))
            loss = (max(a[0] for a in after), sum(sorted(a[1] for a in after)) / len(after),
                    p.cost + max(a[2] for a in after), p.key)
            best = min(best, loss)
        return best

    try:
        worst, _, _, key = solve(all_worlds, (1 << len(choices)) - 1, reads, budget, additional_outages)
    except Limit:
        return JointChoice("search_incomplete", supports)
    finally:
        solve.cache_clear()
    return JointChoice("model_conditional", supports, key or None, worst)
