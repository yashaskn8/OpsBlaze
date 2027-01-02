"""Read-only trace evidence; client peer names are not observed server spans."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from math import isfinite

SpanKey = tuple[str, str]
SpanRow = tuple[str, str, str | None, str, str, float, float, object]
Span = tuple[str, str | None, str, float, float, bool | None]
MAX_ROWS = 500_000


def _id(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value and value.isprintable()


def _number(value: object, bound: int) -> bool:
    # Compare before float conversion: arbitrarily large Python integers can overflow.
    return type(value) in (float, int) and -bound <= value <= bound and isfinite(value)


def _status(value: object) -> bool | None:
    """HTTP status or explicit status text; bare gRPC/OTel enum numbers are ambiguous."""
    if isinstance(value, str):
        if len(value) > len("STATUS_CODE_ERROR"):
            return None
        text = value.strip().upper()
        if text in {"OK", "SUCCESS", "STATUS_CODE_OK"}:
            return False
        if text in {"ERROR", "FAILED", "FAIL", "ERR", "STATUS_CODE_ERROR"}:
            return True
        if len(text) == 3 and text.isascii() and text.isdecimal():
            value = int(text)
    if type(value) is int:
        if 200 <= value <= 299:
            return False
        if 400 <= value <= 599:
            return True
    return None


def overlap_us(parent: Span, start: float, duration: float) -> tuple[float, float]:
    """Child interval in parent-relative microseconds; empty iff right <= left."""
    offset = (start - parent[3]) * 1_000_000
    return max(0.0, offset), min(parent[4], offset + duration)


def _cycle_members(spans: dict[SpanKey, Span]) -> set[SpanKey]:
    """Iterative linear traversal; quarantine contradictory parent cycles without recursion."""
    visited: set[SpanKey] = set()
    cycles: set[SpanKey] = set()
    for key in spans:
        if key in visited:
            continue
        path: dict[SpanKey, int] = {}
        current = key
        while current in spans and current not in visited:
            if current in path:
                cycles.update(node for node, i in path.items() if i >= path[current])
                break
            path[current] = len(path)
            parent = spans[current][1]
            if parent is None:
                break
            current = (current[0], parent)
        visited.update(path)
    return cycles


@dataclass(frozen=True)
class SpanObservations:
    spans: dict[SpanKey, Span]
    child_wall_us: dict[SpanKey, float]
    overlapping_failed_child: set[SpanKey]
    counts: dict[str, int]


def observe_spans(rows: Iterable[SpanRow], *, max_rows: int = MAX_ROWS) -> SpanObservations:
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS:
        raise ValueError("span row budget must be an integer within the hard cap")
    spans: dict[SpanKey, Span] = {}
    conflicts: set[SpanKey] = set()
    consumed = invalid = duplicates = 0
    for row in islice(rows, max_rows):
        consumed += 1
        if not isinstance(row, (tuple, list)) or len(row) != 8:
            invalid += 1
            continue
        tid, sid, pid, svc, op, start, duration, status = row
        if not (_id(tid, 256) and _id(sid, 256) and _id(svc, 512)
                and (pid in (None, "") or _id(pid, 256))
                and isinstance(op, str) and len(op) <= 2048
                and _number(start, 253402300799) and _number(duration, 2**53)
                and duration >= 0):
            invalid += 1
            continue
        key = (tid, sid)
        span = (svc, pid or None, op, float(start), float(duration), _status(status))
        if key in conflicts:
            continue
        if key not in spans:
            spans[key] = span
        elif spans[key] == span:
            duplicates += 1
        else:
            conflicts.add(key)
            del spans[key]

    cycles = _cycle_members(spans)
    for key in cycles:
        del spans[key]

    intervals: dict[SpanKey, list[tuple[float, float]]] = defaultdict(list)
    failed: set[SpanKey] = set()
    no_overlap = 0
    for (tid, _), (_, pid, _, start, duration, is_error) in spans.items():
        key = (tid, pid) if pid else None
        if key is None or key not in spans:
            continue
        parent = spans[key]
        a, b = overlap_us(parent, start, duration)
        if a >= b:
            no_overlap += 1
            continue
        intervals[key].append((a, b))
        if is_error is True:
            failed.add(key)
    covered: dict[SpanKey, float] = {}
    for key, segments in intervals.items():
        end = total = 0.0
        for a, b in sorted(segments):
            if b > end:
                total += b - max(a, end)
                end = b
        covered[key] = min(spans[key][4], total)

    return SpanObservations(spans, covered, failed, {
        "rows_read": consumed, "row_budget_reached": int(consumed == max_rows),
        "invalid_rows": invalid, "identical_replays": duplicates,
        "conflicting_identities": len(conflicts), "cyclic_identities": len(cycles),
        "unique_observed_spans": len(spans), "nonoverlapping_parent_links": no_overlap,
    })
