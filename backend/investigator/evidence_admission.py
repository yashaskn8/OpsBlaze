"""Shared pure admission boundary for diagnosis and metered evidence selection.

Admission checks record identity, envelope, freshness/digest and cross-record
citation consistency. They do not authenticate external collector claims.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from backend.investigator.evidence_model import EVIDENCE_SOURCE_KINDS, FreshnessState, OperationalEvidenceRecord


def _valid_citation_scope(record: OperationalEvidenceRecord) -> bool:
    """An auditable artifact reference and a named sub-observation target."""
    return (
        isinstance(record, OperationalEvidenceRecord)
        and isinstance(record.evidence_id, str) and 0 < len(record.evidence_id) <= 256
        and record.evidence_id == record.evidence_id.strip() and record.evidence_id.isprintable()
        and isinstance(record.target_service, str) and 0 < len(record.target_service) <= 128
    )


AdmissionState = FreshnessState | Literal["INVALID_ENVELOPE"]


def _valid_evidence_envelope(record: OperationalEvidenceRecord) -> bool:
    """Integrity of payload bytes does not authenticate a malformed source envelope.

    Match the normalized builder's source/availability/freshness types and
    require an ordered aware evidence clock. This is not external provenance.
    """
    if (not isinstance(record.source_kind,str) or record.source_kind not in EVIDENCE_SOURCE_KINDS
            or not isinstance(record.source_id,str) or not 0 < len(record.source_id) <= 128
            or not isinstance(record.source_version,str) or not 0 < len(record.source_version) <= 256
            or (record.target_version is not None and
                (not isinstance(record.target_version,str) or not 0 < len(record.target_version) <= 256))
            or not isinstance(record.availability,str) or record.availability not in ("OBSERVED","MISSING","UNAVAILABLE")
            or type(record.freshness_window_seconds) is not int
            or not 1 <= record.freshness_window_seconds <= 86400
            or not isinstance(record.payload,dict)
            or not isinstance(record.observed_at,datetime) or not isinstance(record.ingested_at,datetime)):
        return False
    try:
        return (record.observed_at.tzinfo is not None and record.ingested_at.tzinfo is not None
                and record.observed_at.utcoffset() is not None and record.ingested_at.utcoffset() is not None
                and record.observed_at <= record.ingested_at)
    except (TypeError, ValueError, OverflowError):
        return False


def _conflicting_citations(
    classified: list[tuple[OperationalEvidenceRecord, AdmissionState]],
) -> set[str]:
    """Quarantine IDs that cannot uniquely identify an auditable observation.

    A persisted ops.health aggregate intentionally projects multiple services
    under the same artifact reference. Its source, version and collection
    clock are shared, but each named service has its own observed clock and
    payload. No other receipt may masquerade as a multi-target or cross-kind
    observation. This is an internal consistency check, not source authority.
    """
    groups: dict[str, list[tuple[OperationalEvidenceRecord, AdmissionState]]] = {}
    for rec, state in classified:
        groups.setdefault(rec.evidence_id, []).append((rec, state))
    conflicts: set[str] = set()
    for citation, group in groups.items():
        if len(group) == 1:
            continue
        origin = group[0][0]
        envelope = (origin.source_kind, origin.source_id, origin.source_version, origin.ingested_at)
        cells: dict[str, tuple[Any, ...]] = {}
        for rec, state in group:
            if state in {"CORRUPTED", "INVALID_ENVELOPE"} or (rec.source_kind, rec.source_id, rec.source_version, rec.ingested_at) != envelope:
                conflicts.add(citation)
                break
            observed = (rec.observed_at, rec.availability, rec.sha256, rec.freshness_window_seconds, rec.target_version)
            if rec.target_service in cells and cells[rec.target_service] != observed:
                conflicts.add(citation)
                break
            cells[rec.target_service] = observed
        if len(cells) > 1 and not (origin.source_kind == "service_health" and origin.source_id == "ops.health"):
            conflicts.add(citation)
    return conflicts


@dataclass(frozen=True)
class EvidenceAdmission:
    classified: tuple[tuple[OperationalEvidenceRecord, AdmissionState], ...]
    invalid_identity_count: int
    invalid_envelope_ids: tuple[str, ...]
    conflicting_ids: frozenset[str]

    @property
    def fresh_records(self) -> tuple[OperationalEvidenceRecord, ...]:
        """Only admitted, current, uniquely attributable observations."""
        return tuple(r for r, state in self.classified
                     if state == "FRESH" and r.evidence_id not in self.conflicting_ids)


def classify_evidence_records(
    records: Sequence[OperationalEvidenceRecord], now: datetime,
) -> EvidenceAdmission:
    """Classify the *same supplied observations* once under one admission policy."""
    classified: list[tuple[OperationalEvidenceRecord, AdmissionState]] = []
    invalid_identity_count = 0
    invalid_envelopes: list[str] = []
    for record in records:
        if not _valid_citation_scope(record):
            invalid_identity_count += 1
            continue
        if not _valid_evidence_envelope(record):
            invalid_envelopes.append(record.evidence_id)
            classified.append((record, "INVALID_ENVELOPE"))
            continue
        classified.append((record, record.freshness(now)))
    return EvidenceAdmission(
        tuple(classified), invalid_identity_count, tuple(invalid_envelopes),
        frozenset(_conflicting_citations(classified)),
    )
