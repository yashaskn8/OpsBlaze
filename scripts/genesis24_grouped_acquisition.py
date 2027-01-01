"""Exact bounded adaptive acquisition under shared measurement costs.

Offline conditional analysis of explicitly supplied finite worlds. The planner
neither executes a measurement nor assumes any distribution over worlds.
Each atomic action buys a tuple of exact readings at its declared total cost.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import product
from math import prod
from operator import index

from scripts.genesis23_spillover_worlds import interval, summary


class Incomplete(RuntimeError):
    """Declared search budget exhausted; do not publish partial policy."""


def _integer(x):
    if isinstance(x, bool):
        raise TypeError("expected integer")
    return index(x)


def _key(w):
    return (w.exposure, w.origin, w.resource_values, w.node_values, w.service_intervals)


def _canonical(ws):
    return tuple(sorted(set(ws), key=_key))


def _reads(reads):
    r = tuple((kind, _integer(i)) for kind, i in reads)
    if not 1 <= len(r) <= 4 or len(set(r)) != len(r):
        raise ValueError("invalid grouped readings")
    if any(kind not in ("resource", "node", "service") or i < 0 for kind, i in r):
        raise ValueError("invalid read")
    return r


def filter_worlds(feasible, reads, outcome):
    """Apply an actual exact grouped observation (not a predicted outcome)."""
    r = _reads(reads)
    v = tuple(map(_integer, outcome))
    if len(v) != len(r):
        raise ValueError("grouped outcome shape mismatch")
    if feasible is None:
        return None
    conditioned = []
    for w in feasible:
        if all(lo <= x <= hi for (lo, hi), x in zip(
            (interval(w, read) for read in r), v, strict=True
        )):
            a = list(w.service_intervals)
            for (kind, i), x in zip(r, v, strict=True):
                if kind == "service":
                    a[i] = (x, x)
            conditioned.append(replace(w, service_intervals=tuple(a)))
    return _canonical(conditioned)


class _Search:
    def __init__(self, opts, max_work):
        self.opts = opts
        self.max_work = max_work
        self.work = 0
        self._partitions = {}
        self._counts = {}
        self._can = {}

    def tick(self, n=1):
        self.work += n
        if self.work > self.max_work:
            raise Incomplete

    def counts(self, ws):
        if ws not in self._counts:
            self.tick(len(ws) + 1)
            self._counts[ws] = (len({w.exposure for w in ws}), len({w.origin for w in ws}))
        return self._counts[ws]

    def partition(self, ws, name):
        key = ws, name
        if key not in self._partitions:
            reads = self.opts[name][1]
            out = {}
            for w in ws:
                ranges = tuple(range(lo, hi + 1) for lo, hi in (
                    interval(w, r) for r in reads
                ))
                self.tick(prod(len(rng) for rng in ranges))
                for value in product(*ranges):
                    a = list(w.service_intervals)
                    for (kind, i), x in zip(reads, value, strict=True):
                        if kind == "service":
                            a[i] = (x, x)
                    out.setdefault(value, set()).add(replace(w, service_intervals=tuple(a)))
            self._partitions[key] = {v: _canonical(group) for v, group in sorted(out.items())}
        return self._partitions[key]

    def choices(self, ws, left):
        for name, (cost, _) in self.opts.items():
            if cost <= left:
                p = self.partition(ws, name)
                if len(p) > 1:
                    yield name, cost, p

    def possible(self, ws, left, depth, e, o):
        """Existence of a policy whose every leaf meets BOTH bounds."""
        key = ws, left, depth, e, o
        if key in self._can:
            return self._can[key]
        self.tick()
        en, on = self.counts(ws)
        if en <= e and on <= o:
            result = None
        else:
            result = False
            if left and depth:
                for name, cost, p in self.choices(ws, left):
                    if all(self.possible(child, left - cost, depth - 1, e, o)
                           is not False for child in p.values()):
                        result = name
                        break
        self._can[key] = result
        return result

    @staticmethod
    def _first(low, high, probe):
        while low < high:
            mid = (low + high) // 2
            if probe(mid):
                high = mid
            else:
                low = mid + 1
        return low

    def limits(self, ws, left, depth):
        en, on = self.counts(ws)
        e = self._first(1, en, lambda v: self.possible(ws, left, depth, v, on) is not False)
        o = self._first(1, on, lambda v: self.possible(ws, left, depth, e, v) is not False)
        budget = self._first(0, left, lambda v: self.possible(ws, v, depth, e, o) is not False)
        return e, o, budget

    def tree(self, ws, left, depth, e, o):
        name = self.possible(ws, left, depth, e, o)
        if name is False:
            raise AssertionError("infeasible certified policy")
        if name is None:
            return self.leaf(ws)
        cost, _ = self.opts[name]
        return self.branch(name, cost, {
            value: self.tree(child, left - cost, depth - 1, e, o)
            for value, child in self.partition(ws, name).items()
        })

    def leaf(self, ws):
        en, on = self.counts(ws)
        return {"action": None, "cost": 0, "children": {}, "worst_exposure": en,
                "worst_origins": on, "max_cost": 0}

    def branch(self, name, cost, children):
        self.tick(len(children))
        return {"action": name, "cost": cost, "children": children,
                "worst_exposure": max(v["worst_exposure"] for v in children.values()),
                "worst_origins": max(v["worst_origins"] for v in children.values()),
                "max_cost": cost + max(v["max_cost"] for v in children.values())}

    def receding(self, ws, left):
        """Replan after each actual read with exact two-action lookahead."""
        if self.counts(ws) == (1, 1) or not left:
            return self.leaf(ws)
        e, o, budget = self.limits(ws, left, 2)
        name = self.possible(ws, budget, 2, e, o)
        if name is None:
            return self.leaf(ws)
        cost, _ = self.opts[name]
        return self.branch(name, cost, {
            value: self.receding(child, left - cost)
            for value, child in self.partition(ws, name).items()
        })

    def width(self, ws, left):
        if self.counts(ws) == (1, 1) or not left:
            return self.leaf(ws)
        best = None
        for name, cost, p in self.choices(ws, left):
            if best is None or len(p) * best[1] > len(best[2]) * cost:
                best = name, cost, p
        if best is None:
            return self.leaf(ws)
        name, cost, p = best
        return self.branch(name, cost, {
            value: self.width(child, left - cost) for value, child in p.items()
        })


def plan(feasible, menu, *, max_cost=4, planning_budget=2000000):
    """Compare exact optimal, exact two-action receding and width-greedy policies.

    Minimize lexicographically (max leaf exposure-set count, max leaf
    origin-set count, max total acquisition cost). No priors/probabilities.
    Both ambiguity maxima must hold across ALL possible observation outcomes.
    The full result is absent if ANY of the matched comparisons exceeds bounds.
    """
    max_cost, planning_budget = map(_integer, (max_cost, planning_budget))
    if not 0 <= max_cost <= 4 or not 0 <= planning_budget <= 5000000:
        raise ValueError("planning bound exceeded")
    options = {}
    for name, cost, r in menu:
        if len(options) >= 24:
            raise ValueError("menu bound exceeded")
        cost, r = _integer(cost), _reads(r)
        if (not isinstance(name, str) or not name or len(name) > 64
                or name in options or not 1 <= cost <= 4):
            raise ValueError("invalid action")
        options[name] = (cost, r)
    if feasible is not None:
        feasible = _canonical(feasible)
        if len(feasible) > 200000:
            raise ValueError("world bound exceeded")
        # Validate even unaffordable reads so malformed inputs do not pass.
        for w in feasible:
            for _, r in options.values():
                for read in r:
                    interval(w, read)
    before = summary(feasible)
    result = {"status": before["status"], "before": before, "optimal": None,
              "receding_two": None, "width": None}
    if before["status"] != "complete":
        return result
    opts = dict(sorted(options.items(), key=lambda p: (p[1][0], p[0])))
    search = _Search(opts, planning_budget)
    try:
        e, o, cost = search.limits(feasible, max_cost, max_cost)
        optimal = search.tree(feasible, cost, max_cost, e, o)
        receding = search.receding(feasible, max_cost)
        width = search.width(feasible, max_cost)
    except Incomplete:
        return {**result, "status": "incomplete", "work": search.work}
    return {**result, "optimal": optimal, "receding_two": receding,
            "width": width, "work": search.work}
