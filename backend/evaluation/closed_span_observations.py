"""Explicit clock/outcome admission for an opt-in archival RCA challenger.

A span's start is not the availability time of its duration or final outcome.
This adapter needs separate receipt timestamps for historical as-of evidence.
It is deliberately not a producer, ingestion route, or live execution path.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from math import isfinite, ulp

from backend.evaluation.enriched_rca_features import extract_observed_trace_features
from backend.evaluation.observed_spans import MAX_ROWS, SpanRow


@dataclass(frozen=True)
class TypedSpanOutcome:
    otel_status: str | None = None
    http_response_status: int | None = None
    span_kind: str | None = None


@dataclass(frozen=True)
class ClosedSpanObservation:
    row: SpanRow
    received_at_s: float | None


def explicit_outcome(value: object) -> str | None:
    """Only explicit typed span outcomes are counted; HTTP is a different layer."""
    if not isinstance(value, TypedSpanOutcome):
        return None
    status = value.otel_status
    if not isinstance(status, str) or len(status) > 16:
        return None
    code = value.http_response_status
    if code is not None and (type(code) is not int or not 100 <= code <= 599):
        return None
    kind = value.span_kind
    if kind is not None and (not isinstance(kind, str) or len(kind) > 32):
        return None
    status = status.upper()
    if status == "ERROR":
        return "Error"
    if status != "OK":
        return None
    if code is not None and (
        code >= 500 or (400 <= code < 500 and (kind or "").upper() in {"CLIENT", "SPAN_KIND_CLIENT"})
    ):
        return None  # contradictory response and explicit successful outcome
    return "Ok"


def valid_scope_token(value: object) -> bool:
    """Opaque scope identifier, not a service label or credentials."""
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _clock(value: object) -> bool:
    return type(value) in (int, float) and -253402300799 <= value <= 253402300799 and isfinite(value)


def _complete_before(start: float, duration_us: float, cutoff: float) -> bool:
    """Conservative float-clock comparison; near equality cannot prove availability.

    One float ULP per endpoint bounds submicrosecond conversion uncertainty at
    large epoch values. Strict inequality avoids accepting an outcome whose
    end is indistinguishable from the cutoff at the available resolution.
    """
    margin_us = (cutoff - start) * 1_000_000
    resolution_us = max(ulp(float(cutoff)), ulp(float(start))) * 2_000_000
    return duration_us < margin_us - resolution_us


def extract_closed_span_features(
    observations: Iterable[ClosedSpanObservation],
    *,
    case_token: str,
    reference_start_s: float,
    boundary_s: float,
    query_end_s: float,
    require_receipt_clock: bool = True,
    candidate_services: set[str] | None = None,
    max_rows: int = MAX_ROWS,
) -> dict:
    """Compare completed spans in explicit half-open start windows.

    Bounded admitted rows retain only typed span outcomes. A missing receipt
    clock is *never* as-of evidence. Event-time-only analysis must be opted into
    separately and its receipt is tagged so the as-of scorer cannot consume it.
    An ineligible row is not a normal/healthy observation. Unknown/late spans
    can be informative in another separately modeled censoring analysis.
    """
    if (
        type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS
        or type(require_receipt_clock) is not bool or not valid_scope_token(case_token)
        or not all(_clock(clock) for clock in (reference_start_s, boundary_s, query_end_s))
        or not reference_start_s < boundary_s < query_end_s
    ):
        raise ValueError("invalid trace visibility clock or row budget")
    counters = Counter(scanned=0, invalid=0, outside_start_window=0,
                       incomplete_by_boundary=0, receipt_unknown=0,
                       invalid_receipt_chronology=0, receipt_after_boundary=0,
                       retained=0, retained_receipt_known=0)
    rows = []
    for obs in islice(observations, max_rows):
        counters["scanned"] += 1
        if (
            not isinstance(obs, ClosedSpanObservation)
            or not isinstance(obs.row, (tuple, list)) or len(obs.row) != 8
        ):
            counters["invalid"] += 1
            continue
        start, duration = obs.row[5:7]
        if (
            not _clock(start) or type(duration) not in (int, float)
            or not 0 <= duration <= 2**53 or not isfinite(duration)
        ):
            counters["invalid"] += 1
            continue
        if not reference_start_s <= start < query_end_s:
            counters["outside_start_window"] += 1
            continue
        cutoff = boundary_s if start < boundary_s else query_end_s
        if not _complete_before(start, duration, cutoff):
            counters["incomplete_by_boundary"] += 1
            continue
        receipt = obs.received_at_s
        if receipt is None:
            counters["receipt_unknown"] += 1
            if require_receipt_clock:
                continue
        else:
            if not _clock(receipt) or receipt < start or (
                duration > 0 and not _complete_before(start, duration, receipt)
            ):
                counters["invalid_receipt_chronology"] += 1
                continue
            if receipt >= cutoff:
                counters["receipt_after_boundary"] += 1
                continue
            counters["retained_receipt_known"] += 1
        rows.append((*obs.row[:7], explicit_outcome(obs.row[7])))
        counters["retained"] += 1

    output = extract_observed_trace_features(
        rows, inject_time=boundary_s, candidate_services=candidate_services, max_rows=max_rows
    )
    # Preserve the original input cap, including rows excluded before parsing;
    # a full prefix is not proof that the input iterator ended at the cap.
    output["observation_counts"]["row_budget_reached"] = int(counters["scanned"] == max_rows)
    output["closed_span_receipt"] = {
        **counters,
        "schema": "closed-span-receipt-v2",
        "case_token": case_token,
        "clock_policy": "receipt_bound" if require_receipt_clock else "event_time_only",
        "reference_start_s": reference_start_s,
        "boundary_s": boundary_s,
        "query_end_s": query_end_s,
    }
    return output
