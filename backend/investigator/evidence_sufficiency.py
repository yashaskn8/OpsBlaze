"""Deterministic accounting of supplied evidence envelopes, not diagnosis coverage."""
from __future__ import annotations

from collections import Counter

from backend.investigator.evidence_admission import EvidenceAdmission
from backend.investigator.evidence_model import EVIDENCE_SOURCE_KINDS

_SCOPE = "SUPPLIED_RECORD_ENVELOPES_ONLY_NOT_DIAGNOSTIC_COVERAGE"
_STATES = (
    "ADMITTED_FRESH", "STALE", "MISSING", "UNAVAILABLE", "CORRUPTED",
    "INVALID_ENVELOPE", "CONFLICTING_IDENTITY", "INVALID_IDENTITY", "UNCLASSIFIED",
)


def describe_evidence_admission(
    admission: EvidenceAdmission, *, separately_routed_request_trace_records: int,
) -> dict[str, object]:
    """Account each supplied row once, irrespective of its diagnostic path.

    A conflicting citation is withheld even if its individual envelope looks
    fresh. Underlying corruption in such a group is reported separately rather
    than double-counted. Invalid identities cannot establish a modality. No
    absent, undeclared modality is inferred missing, and repeated records are
    not claimed to constitute independent evidence.
    """
    counts = Counter(dict.fromkeys(_STATES, 0))
    by_kind: dict[str, Counter] = {}
    conflict_corruption_overlap = 0
    for record, state in admission.classified:
        kind = record.source_kind
        modality = kind if isinstance(kind, str) and kind in EVIDENCE_SOURCE_KINDS else "UNSCOPED"
        if record.evidence_id in admission.conflicting_ids:
            outcome = "CONFLICTING_IDENTITY"
            conflict_corruption_overlap += int(state == "CORRUPTED")
        elif state == "FRESH":
            outcome = "ADMITTED_FRESH"
        elif state in _STATES:
            outcome = state
        else:
            outcome = "UNCLASSIFIED"
        counts[outcome] += 1
        by_kind.setdefault(modality, Counter())[outcome] += 1
    if admission.invalid_identity_count:
        counts["INVALID_IDENTITY"] += admission.invalid_identity_count
        by_kind.setdefault("UNSCOPED", Counter())["INVALID_IDENTITY"] += admission.invalid_identity_count
    total = len(admission.classified) + admission.invalid_identity_count
    fresh = counts["ADMITTED_FRESH"]
    routed = separately_routed_request_trace_records
    if type(routed) is not int or not 0 <= routed <= fresh:
        raise ValueError("request trace partition disagrees with supplied admitted records")
    return {
        "scope": _SCOPE,
        "counting_unit": "SUPPLIED_RECORDS_NOT_UNIQUE_OR_INDEPENDENT_OBSERVATIONS",
        "total_supplied_records": total,
        "admitted_fresh_records": fresh,
        "withheld_records": total - fresh,
        "exclusive_admission_counts": dict(counts),
        "by_source_kind": {
            kind: dict(sorted(c.items())) for kind, c in sorted(by_kind.items())
        },
        "conflicting_rows_also_corrupted": conflict_corruption_overlap,
        "ordinary_analysis_fresh_records": fresh - routed,
        "separately_routed_request_trace_records": routed,
        "admission_state": (
            "NO_RECORDS_SUPPLIED" if not total else
            "NO_FRESH_ENVELOPE_ADMITTED" if not fresh else
            "ALL_SUPPLIED_ENVELOPES_ADMITTED" if fresh == total else
            "PARTIAL_ENVELOPE_ADMISSION"
        ),
        "required_telemetry_coverage": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
        "source_authenticity": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
        "causal_certification": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
    }
