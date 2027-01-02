"""Offline extension for multiple attempts. Resolve the operation before ranking."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from math import isfinite

from backend.evaluation.exception_flow import Relation
from backend.evaluation.local_translation import LocalFrame
from backend.evaluation.observed_spans import MAX_ROWS, SpanKey, SpanRow

_DELAYED = {Relation.LOCAL_PLAIN, Relation.LOCAL_SUPPRESSED}


class RepeatedFrame(LocalFrame):
    """Mark joint candidates only if every failed call is individually plausible.

    These intermediate flags require collapse_retries before use. This is
    bounded by the frame's cap on direct children and traceback depth.
    """

    @staticmethod
    def _classify(
        error: Exception, children: dict[int, Exception]
    ) -> dict[int, Relation]:
        links = LocalFrame._classify(error, children)
        if len(links) < 2 or any(r != Relation.RECOVERED for r in links.values()):
            return links
        single = {}
        for key, child in children.items():
            value = LocalFrame._classify(error, {key: child})[key]
            if value not in _DELAYED:
                return links
            single[key] = value
        return single


def collapse_retries(links, routes):
    """A parent may point to one repeated operation, never pick among peers."""
    possible = {k for k, v in links.items() if v in _DELAYED}
    if len(possible) < 2:
        return links
    if possible == routes.keys() and len(set(routes.values())) == 1:
        return links
    return {k: Relation.RECOVERED if k in possible else v for k, v in links.items()}


@dataclass(frozen=True)
class FallbackGroup:
    """Exact attempts in order, with a return observed by the local caller.

    This is trusted in-process instrumentation, not an attestation inferred
    from span names, and not independently sufficient for causal certification.
    """

    members: tuple[SpanKey, ...]
    successful: SpanKey


def attempt_markers(
    rows: list[SpanRow],
    *,
    fallback_groups: Sequence[FallbackGroup] = (),
    links: Mapping[SpanKey, Relation] | None = None,
) -> list[SpanRow]:
    """Project only explicitly observed completed fallback invocations.

    Raw status is retained by default. A shared route is not a retry plan:
    required sibling operations may have exactly the same span names. Never
    mask a child of a failed parent without observed recovery continuity.
    The projection is for offline ranking, not proof of success or causality.
    """
    if len(rows) > MAX_ROWS or len(fallback_groups) > len(rows):
        raise ValueError("attempt observation budget exceeded")
    by_key = {}
    for row in rows:
        tid, sid, _, _, _, _, _, status = row
        key = (tid, sid)
        if key in by_key or status not in ("ERROR", "UNSET", "OK"):
            raise ValueError("duplicate or unsupported attempt")
        by_key[key] = row

    used, masked = set(), set()
    for group in fallback_groups:
        keys = group.members
        if (
            len(keys) < 2
            or len(keys) > len(rows)
            or group.successful != keys[-1]
            or len(set(keys)) != len(keys)
            or any(k in used or k not in by_key for k in keys)
        ):
            raise ValueError("invalid or overlapping fallback group")
        used.update(keys)
        attempts = [by_key[k] for k in keys]
        first = attempts[0]
        parent = by_key.get((first[0], first[2]))
        if (
            parent is None
            or any((r[0], *r[2:5]) != (first[0], *first[2:5]) for r in attempts)
            or any(r[7] != "ERROR" for r in attempts[:-1])
            or attempts[-1][7] == "ERROR"
            or any(
                not isfinite(r[5]) or not isfinite(r[6]) or r[6] < 0 for r in attempts
            )
            or not isfinite(parent[5])
            or not isfinite(parent[6])
            or parent[6] < 0
            or any(
                r[5] < parent[5] - 1e-9
                or r[5] + r[6] / 1_000_000 > parent[5] + parent[6] / 1_000_000 + 1e-9
                for r in attempts
            )
            or any(b[5] < a[5] + a[6] / 1_000_000 - 1e-9 for a, b in pairwise(attempts))
        ):
            raise ValueError("inconsistent fallback group")
        relations = [None if links is None else links.get(key) for key in keys[:-1]]
        if any(relation not in (None, Relation.RECOVERED) for relation in relations):
            continue
        if parent[7] == "ERROR" and any(
            relation != Relation.RECOVERED for relation in relations
        ):
            continue
        masked.update(keys[:-1])
    return [(*row[:7], "UNSET") if row[:2] in masked else row for row in rows]
