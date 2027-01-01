"""Opt-in resource evidence representation; not a detector or response policy.

A caller explicitly binds a single pseudonymous metric producer/asset and declares
the measurement semantics. Declarations are not authenticated by this function.
The existing signed event format, alert rules and analytics report are unchanged.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from pydantic import TypeAdapter

from backend.security_ingest import Identifier, SecurityEventV2

WINDOW = timedelta(minutes=5)
WINDOWS = 48
MAX_EVENTS = 10_000
_IDENTIFIER = TypeAdapter(Identifier)
# A ratio without a declared denominator is not interchangeable with another ratio.
# The floors below are declared descriptive scales, not learned alarm thresholds.
SEMANTICS: dict[str, dict[str, float]] = {
    "cpu_ratio": {
        "processor_utilization_fraction": 0.01,
        "host_1m_load_per_logical_cpu_clamped": 0.01,
    },
    "memory_ratio": {
        "host_memory_usage_fraction": 0.01,
        "process_rss_to_host_ram_fraction": 0.01,
    },
    "disk_ratio": {"filesystem_used_fraction": 0.01},
    "queue_depth": {"queued_items_count": 1.0},
    "error_rate": {"requests_error_fraction": 0.01},
}


def _utc(value: datetime) -> bool:
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _base_result(semantics: str | None, index_count: int, known: int) -> dict[str, Any]:
    return {
        "measurement_semantics": semantics,
        "known_windows": known,
        "required_windows": index_count,
        "state": "insufficient_evidence",
        "latest_maximum": None,
        "reference_median": None,
        "reference_scale": None,
        "descriptive_signed_deviation": None,
        "at_upper_bound": None,
        "censoring": "unknown",
        "reference_windows_at_upper_bound": None,
        "reference_censoring": "unknown",
    }


def resource_observation_diagnostic(
    events: Sequence[SecurityEventV2],
    *,
    tenant: str,
    source: str,
    asset: str,
    until: datetime,
    measurement_semantics: Mapping[str, str],
    receipt_times: Mapping[str, datetime] | None = None,
) -> dict[str, Any]:
    """Describe complete gauge windows for one explicitly declared metric stream.

    Receipt times, if provided, are keyed by event ID within the selected source.
    Missing, invalid, late, or clock-conflicting receipts invalidate their window.
    Without receipt times this is retrospective observation-clock analysis only.
    All dimensions abstain unless the producer's meaning is declared and every
    row in each of 48 windows carries that field. No zero-value imputation.
    This function never asserts a normal reference, anomaly probability, threshold
    decision, cause, security classification, or authorization.
    """
    if not _utc(until) or until.minute % 5 or until.second or until.microsecond or len(events) > MAX_EVENTS:
        raise ValueError("require bounded input and aligned UTC end")
    # A zero-offset instant can belong to a variable-offset timezone. Perform
    # interval arithmetic in fixed UTC, not that zone's wall-clock timeline.
    until = until.astimezone(UTC)
    try:
        start = until - WINDOWS * WINDOW
    except OverflowError as exc:
        raise ValueError("UTC end cannot represent the full evidence window") from exc
    for identity in (tenant, source, asset):
        _IDENTIFIER.validate_python(identity, strict=True)
    if set(measurement_semantics) - set(SEMANTICS):
        raise ValueError("unknown resource field declaration")
    for field, meaning in measurement_semantics.items():
        if meaning not in SEMANTICS[field]:
            raise ValueError("unsupported resource measurement declaration")
    if receipt_times is not None and len(receipt_times) > MAX_EVENTS:
        raise ValueError("oversized receipt roster")
    row_counts = [0] * WINDOWS
    present = {field: [0] * WINDOWS for field in SEMANTICS}
    observed_maxima: dict[str, list[float | None]] = {field: [None] * WINDOWS for field in SEMANTICS}
    receipt_unknown: set[int] = set()
    seen: set[str] = set()
    for event in events:
        if (
            not isinstance(event, SecurityEventV2) or event.kind != "metric"
            or (event.tenant, event.source, event.asset) != (tenant, source, asset)
            or not _utc(event.observed)
        ):
            raise ValueError("invalid resource evidence roster")
        observed = event.observed.astimezone(UTC)
        if not start <= observed < until:
            raise ValueError("invalid resource evidence roster")
        _IDENTIFIER.validate_python(event.event_id, strict=True)
        if event.event_id in seen:
            raise ValueError("invalid resource evidence roster")
        seen.add(event.event_id)
        idx = (observed - start) // WINDOW
        if receipt_times is not None:
            received = receipt_times.get(event.event_id)
            if received is None or not _utc(received):
                receipt_unknown.add(idx)
                continue
            received = received.astimezone(UTC)
            if not observed <= received < until:
                receipt_unknown.add(idx)
                continue
        row_counts[idx] += 1
        for field in SEMANTICS:
            value = getattr(event, field)
            if value is None:
                continue
            # Defensive boundary even if a caller used Pydantic's unchecked
            # model_copy/model_construct rather than the validated ingest path.
            limit = 2**53 - 1 if field == "queue_depth" else 1.0
            if (type(value) not in (int, float) or not 0 <= value <= limit
                    or (field == "queue_depth" and type(value) is not int)):
                raise ValueError("invalid resource measurement")
            present[field][idx] += 1
            current = observed_maxima[field][idx]
            if current is None or value > current:
                observed_maxima[field][idx] = float(value)
    fields: dict[str, dict[str, Any]] = {}
    for field, supported_meanings in SEMANTICS.items():
        meaning = measurement_semantics.get(field)
        maxima = [
            observed_maxima[field][idx]
            if row_counts[idx] and present[field][idx] == row_counts[idx] and idx not in receipt_unknown
            else None
            for idx in range(WINDOWS)
        ]
        known = sum(value is not None for value in maxima)
        result = _base_result(meaning, WINDOWS, known)
        fields[field] = result
        if meaning is None:
            result["state"] = "measurement_semantics_unknown"
            continue
        latest = maxima[-1]
        result["latest_maximum"] = latest
        if field != "queue_depth":
            ref_known = [value for value in maxima[:-1] if value is not None]
            if ref_known:
                result["reference_windows_at_upper_bound"] = sum(value == 1.0 for value in ref_known)
                if meaning == "host_1m_load_per_logical_cpu_clamped":
                    result["reference_censoring"] = (
                        "possible" if any(value == 1.0 for value in ref_known)
                        else ("not_at_cap" if len(ref_known) == WINDOWS - 1 else "unknown")
                    )
                else:
                    result["reference_censoring"] = "not_asserted_for_declared_measurement"
        if latest is not None and field != "queue_depth":
            result["at_upper_bound"] = latest == 1.0
            if meaning == "host_1m_load_per_logical_cpu_clamped":
                # A legacy signed 1.0 could be a true ratio of one, rounding, or
                # actual overload. Uncensored severity is not in the signed V2 field.
                result["censoring"] = "possible" if latest == 1.0 else "not_at_cap"
            else:
                result["censoring"] = "not_asserted_for_declared_measurement"
        if known != WINDOWS:
            continue
        # All 47 preceding windows are observed, but not certified normal.
        history = [value for value in maxima[:-1] if value is not None]
        assert latest is not None and len(history) == WINDOWS - 1
        center = median(history)
        scale = max(supported_meanings[meaning], 1.4826 * median([abs(value - center) for value in history]))
        result.update(
            state="descriptive_only",
            reference_median=center,
            reference_scale=scale,
            descriptive_signed_deviation=math.asinh((latest - center) / scale),
        )
    return {
        "version": "resource-observation-diagnostic-v1",
        "tenant": tenant,
        "source": source,
        "asset": asset,
        "until": until.isoformat(),
        "clock_basis": "observation_time_retrospective" if receipt_times is None else "caller_declared_receipt_time",
        "windows_with_missing_or_invalid_receipt": len(receipt_unknown),
        "measurement_semantics_verified": False,
        "sampling_completeness_verified": False,
        "reference_verified_normal": False,
        "classification": "not_assessed",
        "effect_authorized": False,
        "promotion_eligible": False,
        "fields": fields,
    }
