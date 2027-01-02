"""Project bounded decision-time accounting without granting diagnostic authority.

This receipt is an optional, passive display of the native evaluation ledger.
It does not authenticate a source, reconstruct missing historical admissions,
or affect diagnosis. Unsupported or malformed data is reported as absent.
"""
from __future__ import annotations

from datetime import UTC, datetime

_VERSION = "historical-admission-v1"
_MAX_RECORDS = 1_000_000
_STATES = (
    "ADMITTED_FRESH", "STALE", "MISSING", "UNAVAILABLE", "CORRUPTED",
    "INVALID_ENVELOPE", "CONFLICTING_IDENTITY", "INVALID_IDENTITY", "UNCLASSIFIED",
)
_LIMITATION = "NOT_ESTABLISHED_BY_ADMISSION_LEDGER"
_CONSTANTS = {
    "scope": "SUPPLIED_RECORD_ENVELOPES_ONLY_NOT_DIAGNOSTIC_COVERAGE",
    "counting_unit": "SUPPLIED_RECORDS_NOT_UNIQUE_OR_INDEPENDENT_OBSERVATIONS",
    "required_telemetry_coverage": _LIMITATION,
    "source_authenticity": _LIMITATION,
    "causal_certification": _LIMITATION,
}
_COUNTS = (
    "total_supplied_records",
    "admitted_fresh_records",
    "withheld_records",
    "ordinary_analysis_fresh_records",
    "separately_routed_request_trace_records",
)
_FIELDS = (*_CONSTANTS, *_COUNTS, "exclusive_admission_counts", "admission_state")


def _utc_text(stamp: object) -> str | None:
    if type(stamp) is not datetime or stamp.tzinfo is None:
        return None
    try:
        if stamp.utcoffset() is None:
            return None
        return stamp.astimezone(UTC).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _canonical_timestamp(text: object) -> bool:
    if type(text) is not str or not 25 <= len(text) <= 32:
        return False
    try:
        return _utc_text(datetime.fromisoformat(text)) == text
    except (TypeError, ValueError, OverflowError):
        return False


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX_RECORDS


def _fields_match(value: dict, fields: tuple[str, ...]) -> bool:
    return (
        len(value) == len(fields)
        and all(type(key) is str and key in fields for key in value)
    )


def _accounting(value: dict) -> dict | None:
    if any(type(value.get(key)) is not str or value[key] != expected
           for key, expected in _CONSTANTS.items()):
        return None
    if not all(_count(value.get(key)) for key in _COUNTS):
        return None
    counts = value.get("exclusive_admission_counts")
    if (type(counts) is not dict or not _fields_match(counts, _STATES)
            or not all(_count(counts[key]) for key in _STATES)):
        return None
    total = value["total_supplied_records"]
    fresh = value["admitted_fresh_records"]
    withheld = value["withheld_records"]
    if (
        total != fresh + withheld
        or total != sum(counts.values())
        or counts["ADMITTED_FRESH"] != fresh
        or fresh != (
            value["ordinary_analysis_fresh_records"]
            + value["separately_routed_request_trace_records"]
        )
    ):
        return None
    expected_state = (
        "NO_RECORDS_SUPPLIED" if total == 0 else
        "NO_FRESH_ENVELOPE_ADMITTED" if fresh == 0 else
        "ALL_SUPPLIED_ENVELOPES_ADMITTED" if fresh == total else
        "PARTIAL_ENVELOPE_ADMISSION"
    )
    if (type(value.get("admission_state")) is not str
            or value["admission_state"] != expected_state):
        return None
    # Own a fresh copy of the small fixed set of fields. Never serialize
    # unrelated ledger details, identities, modalities, or raw evidence.
    return {
        **_CONSTANTS,
        **{key: value[key] for key in _COUNTS},
        "exclusive_admission_counts": {key: counts[key] for key in _STATES},
        "admission_state": expected_state,
    }


def build_historical_admission_receipt(
    ledger: object, evaluated_at: datetime,
) -> dict | None:
    """Capture a valid native ledger at the actual supplied evaluation instant."""
    if type(ledger) is not dict:
        return None
    evaluated = _utc_text(evaluated_at)
    accounting = _accounting(ledger)
    if evaluated is None or accounting is None:
        return None
    return {"version": _VERSION, "evaluated_at": evaluated, **accounting}


def project_historical_admission_receipt(value: object) -> dict | None:
    """Read the v1 receipt as historical-only accounting; never backfill it."""
    if (
        type(value) is not dict
        or not _fields_match(value, ("version", "evaluated_at", *_FIELDS))
        or type(value.get("version")) is not str
        or value["version"] != _VERSION
        or not _canonical_timestamp(value.get("evaluated_at"))
    ):
        return None
    accounting = _accounting(value)
    if accounting is None:
        return None
    return {"version": _VERSION, "evaluated_at": value["evaluated_at"], **accounting}
