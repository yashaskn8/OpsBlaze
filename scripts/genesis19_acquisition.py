"""Offline acquisition in a *supplied* finite hypothesis family. No polling or certification.

A world names an estimand, e.g. 'direct+shared'; several structures may agree.
A probe's support can overlap across worlds. Outcome probabilities are not inputs.
A conclusion is conditional on the supplied family being exhaustive AND its supports
being valid. No interface to production effects, raw telemetry, cache, or credentials.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

_MAX_WORLDS = 24
_MAX_PROBES = 8
_MAX_OUTCOMES = 8
_MAX_STATES = 12_000


@dataclass(frozen=True)
class Probe:
    key: str
    cost: int
    supports: tuple[frozenset[str], ...]


@dataclass(frozen=True)
class Decision:
    status: str
    label: str | None
    next_probe: str | None
    worst_labels: int | None
    survivors: tuple[int, ...]
    spent: int
    reads_used: int


class _SearchLimit(Exception):
    """No admissible policy bound was established before the work limit."""


def _name(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 256 and bool(value.strip())


def plan(
    decisions: tuple[str, ...],
    probes: tuple[Probe, ...],
    *,
    reads: int,
    budget: int,
    history: tuple[tuple[str, str | None], ...] = (),
    additional_outages: int = 0,
) -> Decision:
    """Solve a bounded AND/OR decision tree, or return an explicit incomplete state.

    Each distinct *predicted* outcome is an AND branch. Minimize worst remaining
    estimand count, then recursive uniform-branch mean ambiguity (only a tie
    convention), then worst total cost, then probe name. Unavailability is not a
    negative measurement: it consumes the read and preserves every live world.
    Reported lookahead allows up to additional_outages future reads to fail without
    narrowing support. This is a remaining allowance, not a lifetime count; it
    defaults to zero (available-read model). No unbounded availability guarantee. History must be ingressed from authorized,
    fresh, same-scope observations by the caller; this pure function is NOT that
    admission boundary. No priors and no default action or automatic promotion.
    """
    if type(reads) is not int or not 0 <= reads <= _MAX_PROBES:
        raise ValueError("invalid read cap")
    if type(additional_outages) is not int or not 0 <= additional_outages <= _MAX_PROBES:
        raise ValueError("invalid additional outage cap")
    if type(budget) is not int or budget < 0:
        raise ValueError("invalid cost cap")
    if not isinstance(decisions, tuple) or not 0 < len(decisions) <= _MAX_WORLDS:
        raise ValueError("expected 1..24 admissible worlds")
    if not all(_name(x) for x in decisions):
        raise ValueError("invalid decision label")
    if not isinstance(probes, tuple) or len(probes) > _MAX_PROBES:
        raise ValueError("expected at most 8 probe specifications")
    lookup: dict[str, int] = {}
    masks: list[dict[str, int]] = []
    for i, p in enumerate(probes):
        if not isinstance(p, Probe) or not _name(p.key) or p.key in lookup:
            raise ValueError("invalid or duplicate probe key")
        if type(p.cost) is not int or p.cost <= 0:
            raise ValueError("invalid probe cost")
        if not isinstance(p.supports, tuple) or len(p.supports) != len(decisions):
            raise ValueError("supply prospective outcomes for every admissible world")
        bins: dict[str, int] = {}
        for n, vals in enumerate(p.supports):
            if not isinstance(vals, frozenset) or not 0 < len(vals) <= _MAX_OUTCOMES:
                raise ValueError("missing or excessive prospective support")
            for v in vals:
                if not _name(v):
                    raise ValueError("invalid prospective outcome")
                bins[v] = bins.get(v, 0) | (1 << n)
            if len(bins) > _MAX_OUTCOMES:
                raise ValueError("too many distinct outcomes")
        masks.append(bins)
        lookup[p.key] = i

    if not isinstance(history, tuple) or len(history) > reads:
        raise ValueError("invalid/excess history")
    live = (1 << len(decisions)) - 1
    spent = seen = 0
    for entry in history:
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError("malformed observation")
        key, value = entry
        if not _name(key) or key not in lookup or (value is not None and not _name(value)):
            raise ValueError("invalid observation")
        i = lookup[key]
        spent += probes[i].cost
        if seen & (1 << i) or spent > budget:
            raise ValueError("duplicate read or budget exceeded")
        seen |= 1 << i
        if value is not None:
            live &= masks[i].get(value, 0)
    surviving = tuple(i for i in range(len(decisions)) if live & (1 << i))
    labels = {decisions[i] for i in surviving}

    def record(status, *, key=None, label=None, worst=None):
        return Decision(status, label, key, worst, surviving, spent, len(history))

    if not labels:
        return record("CONTRADICTORY")
    if len(labels) == 1:
        return record("CONDITIONAL", label=next(iter(labels)), worst=1)
    states = 0

    @lru_cache(maxsize=None)
    def solve(worlds: int, todo: int, left: int, money: int, outage: int):
        nonlocal states
        states += 1
        if states > _MAX_STATES:
            raise _SearchLimit
        size = len({label for i, label in enumerate(decisions) if worlds & (1 << i)})
        # Stopping is always permitted; tie on value prefers zero extra cost.
        best = (size, float(size), 0, "")
        if size == 1 or left == 0:
            return best
        for i, p in enumerate(probes):
            bit = 1 << i
            if not todo & bit or p.cost > money:
                continue
            groups = tuple(m & worlds for m in masks[i].values() if m & worlds)
            if all(group == worlds for group in groups):
                continue
            after = [solve(g, todo ^ bit, left - 1, money - p.cost, outage) for g in groups]
            if outage:
                # One paid read failed; every still-admissible world survives.
                after.append(solve(worlds, todo ^ bit, left - 1, money - p.cost, outage - 1))
            score = (
                max(x[0] for x in after),
                sum(sorted(x[1] for x in after)) / len(after),
                p.cost + max(x[2] for x in after),
                p.key,
            )
            best = min(best, score)
        return best

    try:
        worst, _, _, key = solve(
            live, ((1 << len(probes)) - 1) ^ seen, reads - len(history), budget - spent,
            min(additional_outages, reads - len(history)),
        )
    except _SearchLimit:
        return record("SEARCH_INCOMPLETE")
    finally:
        solve.cache_clear()
    if key:
        return record("PROBE", key=key, worst=worst)
    return record("UNRESOLVED", worst=worst)
