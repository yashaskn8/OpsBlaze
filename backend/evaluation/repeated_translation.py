"""Offline extension for multiple attempts. Resolve the operation before ranking."""

from backend.evaluation.exception_flow import Relation
from backend.evaluation.local_translation import LocalFrame
from backend.evaluation.observed_spans import MAX_ROWS, SpanRow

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


def attempt_markers(rows: list[SpanRow]) -> list[SpanRow]:
    """Derived markers for complete alternatives under one synchronous parent.

    Require a known fallback plan. A single unmarked alternative means
    "all failed" is unsupported. It does not establish a successful call.
    Retain the original observations separately for the comparator.
    """
    if len(rows) > MAX_ROWS:
        raise ValueError("attempt observation budget exceeded")
    seen, partial = set(), set()
    for tid, sid, parent, service, op, _, _, status in rows:
        if (tid, sid) in seen or status not in ("ERROR", "UNSET", "OK"):
            raise ValueError("duplicate or unsupported attempt")
        seen.add((tid, sid))
        if parent and status != "ERROR":
            partial.add((tid, parent, service, op))
    return [
        (*r[:7], "UNSET")
        if r[7] == "ERROR" and (r[0], r[2], r[3], r[4]) in partial
        else r
        for r in rows
    ]
