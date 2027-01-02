"""Request-level failure localization for a single isolated, stable tracing source.

An ERROR mark is an observation. An unmarked span need not be a successful
business outcome. A linked failure is a hypothesis, never an effect permit.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from backend.evaluation.observed_spans import MAX_ROWS, Span, SpanRow, observe_spans

Route = tuple[str, str]


@dataclass(frozen=True)
class Request:
    entry: Route
    calls: frozenset[Route]
    marked: frozenset[Route]
    # Depth only along uninterrupted, temporally nested ERROR chains.
    chain: dict[Route, int]
    leaves: frozenset[Route]


def _request(spans: dict[str, Span]) -> Request | None:
    roots = [key for key, row in spans.items() if not row[1]]
    if len(roots) != 1:
        return None
    children = defaultdict(list)
    marked, calls = set(), set()
    for key, (service, parent, op, start, duration, failure) in spans.items():
        if parent:
            if parent not in spans:
                return None
            _, _, _, parent_start, parent_duration, _ = spans[parent]
            offset = (start - parent_start) * 1e6
            end = offset + duration
            # Independent seconds-to-float and microsecond conversions can
            # round a shared endpoint apart. Allow representation error only.
            rounding = (math.ulp(start) + math.ulp(parent_start)) * 1e6 + (
                math.ulp(offset)
                + math.ulp(duration)
                + math.ulp(end)
                + math.ulp(parent_duration)
            )
            if start < parent_start or end - parent_duration > rounding:
                return None
            children[parent].append(key)
        calls.add((service, op))
        if failure is True:
            marked.add((service, op))
    root = roots[0]
    chain: dict[Route, int] = {}
    leaves = set()
    queue = [(root, 0)]
    while queue:
        key, depth = queue.pop()
        service, _, op, _, _, failure = spans[key]
        if failure is not True:
            continue
        route = service, op
        chain[route] = max(chain.get(route, 0), depth)
        failed = [c for c in children[key] if spans[c][-1] is True]
        if not failed:
            leaves.add(route)
        queue.extend((c, depth + 1) for c in failed)
    return Request(
        (spans[root][0], spans[root][2]),
        frozenset(calls),
        frozenset(marked),
        chain,
        frozenset(leaves),
    )


def collect_requests(
    rows: Iterable[SpanRow], *, max_rows: int = MAX_ROWS
) -> dict[str, Request]:
    data = observe_spans(rows, max_rows=max_rows)
    if data.counts["row_budget_reached"]:
        raise ValueError("partial span budget cannot establish request membership")
    if any(
        data.counts[k]
        for k in ("cyclic_identities", "conflicting_identities", "invalid_rows")
    ):
        raise ValueError("invalid or ambiguous trace identity")
    groups = defaultdict(dict)
    for (trace, key), span in data.spans.items():
        groups[trace][key] = span
    return {
        t: request
        for t, group in groups.items()
        if (request := _request(group)) is not None
    }


def upper_tail(a: int, b: int, n: int, m: int) -> float:
    """One-sided conditional hypergeometric tail without factorial-sized integers."""
    if not 0 <= a <= n or not 0 <= b <= m:
        raise ValueError("event counts outside denominator")
    if not a or b == m:
        return 1.0
    if a * m < b * n:
        return 1.0 - upper_tail(b + 1, a - 1, m, n)

    def log_choose(total, k):
        return math.lgamma(total + 1) - math.lgamma(k + 1) - math.lgamma(total - k + 1)

    term = math.exp(log_choose(n, a) + log_choose(m, b) - log_choose(n + m, a + b))
    tail = term
    while a < n and b and term:
        term *= ((n - a) * b) / ((a + 1) * (m - b + 1))
        a, b = a + 1, b - 1
        tail += term
    return min(1.0, tail)


def _ends(group: list[Request], family: int):
    """Count a request only at its deepest supported unambiguous failure."""
    entry = group[0].entry
    exposed, unmarked, connected, background = (
        Counter(),
        Counter(),
        Counter(),
        Counter(),
    )
    for r in group:
        if r.chain:
            exposed.update(r.calls)
            connected.update(r.chain.keys())
        else:
            unmarked.update(r.calls)
            background.update(r.marked)
    supported = {entry}
    for route, n in exposed.items():
        if route == entry or not unmarked[route]:
            continue
        tail = upper_tail(connected[route], background[route], n, unmarked[route])
        if tail <= 0.01 / (len(exposed) * family):
            supported.add(route)
    for index, r in enumerate(group):
        if not r.chain:
            continue
        if any(route != entry and not unmarked[route] for route in r.chain):
            # An uncomparable failed child does not exonerate itself
            # or establish that its caller was the source.
            continue
        depth = max(d for route, d in r.chain.items() if route in supported)
        frontier = {
            s for (s, op), d in r.chain.items() if d == depth and (s, op) in supported
        }
        if len(frontier) == 1:
            yield index, next(iter(frontier))


def rank_origins(
    before: dict[str, Request], after: dict[str, Request]
) -> list[tuple[str, int]]:
    """Require a changed entry, then remove unrelated handled errors.

    Compare each downstream route's connected failures with its background
    error rate on other post-change requests to that same entry. Count each
    trace once. No arbitrary tie-breaking across competing explanations.
    """
    if not before.keys().isdisjoint(after):
        raise ValueError("reference and incident traces overlap")
    reference, errors = Counter(), Counter()
    for request in before.values():
        reference[request.entry] += 1
        errors[request.entry] += bool(request.chain)
    groups = defaultdict(list)
    for request in after.values():
        groups[request.entry].append(request)
    votes = Counter()
    for entry, group in groups.items():
        if not reference[entry]:
            continue
        failed = [r for r in group if r.chain]
        if not failed or upper_tail(
            len(failed), errors[entry], len(group), reference[entry]
        ) > 0.01 / len(groups):
            continue
        votes.update(service for _, service in _ends(group, len(groups)))
    ranked = sorted(votes.items(), key=lambda item: (-item[1], item[0]))
    return [] if len(ranked) > 1 and ranked[0][1] == ranked[1][1] else ranked


def rank_changed_origins(
    before: dict[str, Request],
    after: dict[str, Request],
    *,
    separate_background: bool = False,
    fixed_paths: bool = False,
) -> list[tuple[str, float]]:
    """Test changes in the distribution of failure endpoints per entry.

    Compare terminal assignments, allowing a new fault to replace an old one
    at a stable total rate. The pooled comparator can mistake two simultaneous
    marginal changes for an association. With separate backgrounds, estimate
    the association within each window before comparing its endpoints.
    Match on call sets only when the request plan is fixed before execution
    and completely observed. Conditioning on a failure-dependent path can
    remove the very signal under investigation.
    """
    if not before.keys().isdisjoint(after):
        raise ValueError("reference and incident traces overlap")

    def cohort(request):
        return (request.entry, request.calls) if fixed_paths else request.entry

    groups = defaultdict(list)
    for r in before.values():
        groups[cohort(r)].append(r)
    sizes = {key: len(group) for key, group in groups.items()}
    for r in after.values():
        key = cohort(r)
        if key in sizes:
            groups[key].append(r)
    scores = {}
    for key, group in groups.items():
        m = sizes[key]
        n = len(group) - m
        if not n:
            continue
        if separate_background:
            old = Counter(service for _, service in _ends(group[:m], len(groups)))
            new = Counter(service for _, service in _ends(group[m:], len(groups)))
        else:
            old, new = Counter(), Counter()
            for index, service in _ends(group, len(groups)):
                (old if index < m else new)[service] += 1
        family = len(groups) * len(old.keys() | new.keys())
        measured = {s for r in group[:m] for s, _ in r.calls}
        for service, current in new.items():
            if service not in measured:
                continue
            tail = upper_tail(current, old[service], n, m)
            if tail <= 0.01 / family:
                score = -math.log(max(tail, math.ulp(0.0)))
                scores[service] = max(scores.get(service, 0.0), score)
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [] if len(ranked) > 1 and ranked[0][1] == ranked[1][1] else ranked
