"""Shared outcome completeness semantics for observable telemetry counts."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.security_ingest import AnySecurityEvent


@dataclass(frozen=True, slots=True)
class OutcomeCounts:
    records: int
    known_failures: int
    unresolved: int

    @property
    def complete_failures(self) -> int | None:
        """Exact number of observed failures only for nonempty resolved receipts."""
        return self.known_failures if self.records and not self.unresolved else None


def count_outcomes(rows: Iterable[AnySecurityEvent]) -> OutcomeCounts:
    """Preserve known failures as a lower bound, not an invented zero."""
    records = failed = unresolved = 0
    for row in rows:
        records += 1
        if row.outcome == "failure":
            failed += 1
        elif row.outcome != "success":
            # Invalid/unknown outcomes cannot support a measured zero.
            unresolved += 1
    return OutcomeCounts(records, failed, unresolved)
