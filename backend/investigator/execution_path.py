"""Offline ranking of lost execution checkpoints. No diagnoses or effect authority.

Input is a single isolated source, tenant and instrumentation version. Site IDs
must be stable opaque logger locations, never request bodies or exception text.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

Span = tuple[str, str, str, str, str]  # trace, span, parent, service, operation
Site = tuple[str, str, str, str]  # trace, span, service, location
Route = tuple[str, str, str]  # service, operation, local enclosing operation


@dataclass
class PathWindow:
    calls: dict[Route, set[str]]
    hits: dict[tuple[Route, str], set[str]]
    links: dict[tuple[str, str], set[str]]


def path_window(spans: Iterable[Span], sites: Iterable[Site]) -> PathWindow:
    """Join on source-local identity. Count one opportunity per trace and route."""
    index = {}
    for i, (trace, key, parent, service, op) in enumerate(spans):
        if i >= 250_000:
            raise ValueError("span limit exceeded")
        if not (trace and key):
            continue
        value = (parent, service, op) if service and op else None
        if index.setdefault((trace, key), value) != value:
            index[trace, key] = None
    calls = defaultdict(set)
    routes = {}
    links = defaultdict(set)
    for (trace, key), item in index.items():
        if not item:
            continue
        parent, service, op = item
        caller = index.get((trace, parent))
        enclosing = caller[2] if caller and caller[1] == service else ""
        route = (service, op, enclosing)
        calls[route].add(trace)
        routes[trace, key] = route
        # Only credit propagation along an observed acyclic chain. Do not
        # infer ancestry from trace membership, timing, or service names.
        seen = {key}
        ancestors = set()
        while caller and parent not in seen and len(seen) < 32:
            seen.add(parent)
            parent, upstream, _ = caller
            if upstream != service:
                ancestors.add(upstream)
            caller = index.get((trace, parent))
        if not parent:
            for ancestor in ancestors:
                links[ancestor, service].add(trace)
    hits = defaultdict(set)
    for i, (trace, key, service, site) in enumerate(sites):
        if i >= 500_000:
            raise ValueError("site limit exceeded")
        route = routes.get((trace, key))
        if route and service == route[0] and site:
            hits[route, site].add(trace)
    return PathWindow(dict(calls), dict(hits), dict(links))


def rank_path_loss(before: PathWindow, after: PathWindow) -> list[tuple[str, float]]:
    """Stratified conditional score for reduced site presence, with a referral guard.

    Condition on matched operation traffic and the pooled site count in
    each stratum. The score uses hypergeometric moments, not a calibrated
    probability. Correlated sites and repeated routes may share a request.
    """
    traces = {t for group in before.calls.values() for t in group}
    if any(not traces.isdisjoint(group) for group in after.calls.values()):
        raise ValueError("reference and incident traces overlap")
    channels = defaultdict(set)
    for route, site in after.hits:
        if (route, site) in before.hits:
            channels[route[0]].add(site)
    stats = defaultdict(list)
    opportunities = 0
    for (route, site), previous in before.hits.items():
        service = route[0]
        if not after.calls.get(route) or len(channels[service]) <= int(
            site in channels[service]
        ):
            continue  # no exposure, or no independent evidence of live logging
        old, new = before.calls[route], after.calls[route]
        opportunities += len(new)
        if opportunities > 2_000_000:
            raise ValueError("site comparison limit exceeded")
        observed = after.hits.get((route, site), set())
        n, m = len(old), len(new)
        a, b = len(previous), len(observed)
        total = n + m
        p = (a + b) / total
        delta = (a * m - b * n) / total
        variance = n * m * p * (1 - p) / (total - 1)
        stats[service, site].append((delta, variance, route))
    # Multiplicity guard in standardized score units. It is a fixed
    # screening heuristic, not a family-wise error guarantee.
    floor = math.sqrt(2 * math.log(max(1, len(stats)) / 0.01))
    scores = {}
    missing = defaultdict(set)
    for (service, site), rows in stats.items():
        variance = math.fsum(v for _, v, _ in rows)
        if variance <= 0:
            continue
        score = (math.fsum(d for d, _, _ in rows) - 0.5) / math.sqrt(variance)
        if score < floor:
            continue
        scores[service] = max(scores.get(service, 0), score)
        for delta, _, route in rows:
            if delta > 0:
                missing[service].update(
                    after.calls[route] - after.hits.get((route, site), set())
                )
    # A caller losing its completion marker on the same failed paths
    # provides redundant evidence. Unrelated siblings cannot explain it.
    explained = set()
    for (parent, child), linked in after.links.items():
        if parent in scores and child in scores:
            common = linked & missing[parent] & missing[child]
            if 2 * len(common) > max(len(missing[parent]), len(missing[child])):
                explained.add(parent)
    ranked = sorted(
        ((s, v) for s, v in scores.items() if s not in explained),
        key=lambda x: (-x[1], x[0]),
    )
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return []
    return ranked
