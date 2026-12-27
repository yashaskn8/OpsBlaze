"""Cutoff-bound admission of timestamped read-only investigation evidence."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import TypeVar, TypedDict

T = TypeVar("T")


class TemporalAdmission(TypedDict):
    received: int
    admitted: int
    future: int
    invalid_time: int


def utc_instant(value: object) -> datetime | None:
    """Reject unzoned, malformed and unrepresentable instants without assuming local time."""
    if isinstance(value, str) and 0 < len(value) <= 64:
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    try:
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        return value.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


class AsOfEvidence:
    """An inclusive UTC boundary. Keep only counts for rejected data, never record contents."""

    def __init__(self, until: datetime) -> None:
        cutoff = utc_instant(until)
        if not isinstance(until, datetime) or cutoff is None:
            raise ValueError("timezone-aware investigation cutoff required")
        self.cutoff = cutoff
        self.counts: dict[str, TemporalAdmission] = {}

    def admit(
        self, stream: str, rows: Iterable[T] | None, timestamp: Callable[[T], object]
    ) -> list[T]:
        kept: list[T] = []
        counts = TemporalAdmission(received=0, admitted=0, future=0, invalid_time=0)
        for row in rows or ():
            counts["received"] += 1
            instant = utc_instant(timestamp(row))
            if instant is None:
                counts["invalid_time"] += 1
            elif instant > self.cutoff:
                counts["future"] += 1
            else:
                kept.append(row)
        counts["admitted"] = len(kept)
        self.counts[stream] = counts
        return kept
