"""Read-only export of one already authorized local request trace.

The independently retained acquisition binding is a caller precondition.
A successful match is not collector authentication, runtime probe admission,
durable storage, incident attribution, or permission to act. The original
normalized observation remains in the export; the gateway excerpt is not
a sufficient replacement for that observation.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from backend.investigator.causal_engine import infer_request_origins
from backend.investigator.evidence_admission import classify_evidence_records
from backend.investigator.evidence_model import OperationalEvidenceRecord


@dataclass(frozen=True)
class LocalTraceBinding:
    """Expected acquisition identity and payload pin, retained independently.

    The caller must already have verified measurement authorization and one
    shared monotonic clock coordinate. This value cannot establish either.
    Construct it from that independently retained acquisition receipt, not
    by reflecting the observation being reviewed.
    """

    evidence_id: str
    source_id: str
    source_version: str
    target_service: str
    target_version: str | None
    payload_sha256: str
    observed_at: datetime
    ingested_at: datetime
    freshness_window_seconds: int
    common_clock_id: str
    redaction_count: int = 0


def _text(value: object, maximum: int) -> bool:
    return (type(value) is str and 0 < len(value) <= maximum
            and value == value.strip() and value.isprintable())


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def admit_bound_local_trace(
    record: OperationalEvidenceRecord, *, binding: LocalTraceBinding, now: datetime,
) -> OperationalEvidenceRecord:
    """Validate the independent supplied binding and admit one copied snapshot.

    This proves neither source authentication nor authorization. It deliberately
    performs no timing analysis; current replay calls the analyzer separately.
    """
    if not isinstance(record, OperationalEvidenceRecord) or not isinstance(binding, LocalTraceBinding):
        raise ValueError("MISSING_INDEPENDENT_OBSERVATION_BINDING")
    if (not _aware(now) or not _aware(binding.observed_at) or not _aware(binding.ingested_at)
            or not _text(binding.common_clock_id, 128)
            or type(binding.redaction_count) is not int or binding.redaction_count < 0
            or type(binding.freshness_window_seconds) is not int
            or not 1 <= binding.freshness_window_seconds <= 86400
            or not _text(binding.evidence_id, 128) or not _text(binding.source_id, 128)
            or not _text(binding.target_service, 128)
            or binding.source_version != "request-trace-v1"
            or not isinstance(binding.payload_sha256, str)
            or len(binding.payload_sha256) != 64
            or any(c not in "0123456789abcdef" for c in binding.payload_sha256)):
        raise ValueError("INVALID_ACQUISITION_BINDING")
    if (record.source_kind != "distributed_traces"
            or record.availability != "OBSERVED"
            or (record.evidence_id, record.source_id, record.source_version, record.target_service,
                record.target_version, record.sha256, record.observed_at, record.ingested_at,
                record.freshness_window_seconds, record.redaction_count)
            != (binding.evidence_id, binding.source_id, binding.source_version, binding.target_service,
                binding.target_version, binding.payload_sha256, binding.observed_at, binding.ingested_at,
                binding.freshness_window_seconds, binding.redaction_count)):
        raise ValueError("ACQUISITION_BINDING_MISMATCH")
    if type(record.redaction_count) is not int or record.redaction_count < 0:
        raise ValueError("INVALID_REDACTION_COUNT")
    if not record.verify_integrity():
        raise ValueError("OBSERVATION_DIGEST_MISMATCH")

    # The record is frozen but its payload dictionary is mutable. Replay the
    # same copied payload we will export, and re-check it after copying.
    captured = replace(record, payload=deepcopy(record.payload))
    admission = classify_evidence_records([captured], now)
    if len(admission.fresh_records) != 1 or captured.ingested_at > now or captured.observed_at > now:
        raise ValueError("OBSERVATION_NOT_FRESH_AND_ADMITTED")
    return captured


def export_local_timing_observation(
    record: OperationalEvidenceRecord, *, binding: LocalTraceBinding, now: datetime,
) -> dict[str, Any]:
    """Re-evaluate one complete source-bound trace without asserting cause.

    The existing analyzer defines timing as elapsed outside observed child
    spans, not CPU consumption or server-local execution time. Missing
    timing events never constitute a proof of health. No report can safely
    substitute for retaining the intact observation.
    """
    withheld: dict[str, Any] = {
        "scope": "read_only_local_request_trace_observation",
        "source_authenticity": "NOT_ESTABLISHED_BY_EXPORT",
        "root_set_status": "NOT_ESTABLISHED",
        "causal_certificate": None,
        "auto_execute": False,
        "delivery_authorized": False,
        "timing_events": [],
    }

    def abstain(reason: str) -> dict[str, Any]:
        return {**withheld, "status": "ABSTAIN", "reason": reason}

    try:
        captured = admit_bound_local_trace(record, binding=binding, now=now)
    except ValueError as exc:
        return abstain(str(exc))
    findings = infer_request_origins([captured], [captured], now=now)
    if findings is None:
        return abstain("NO_REQUEST_TRACE_OBSERVATION")

    # The original source hash commits the full normalized payload, not this
    # derived projection. Keep the payload intact even on incomplete capture.
    observation = {
        "evidence_id": captured.evidence_id,
        "source_kind": captured.source_kind,
        "source_id": captured.source_id,
        "source_version": captured.source_version,
        "target_service": captured.target_service,
        "target_version": captured.target_version,
        "observed_at": captured.observed_at.isoformat(),
        "ingested_at": captured.ingested_at.isoformat(),
        "freshness_window_seconds": captured.freshness_window_seconds,
        "availability": captured.availability,
        "redaction_count": captured.redaction_count,
        "payload_sha256": captured.sha256,
        "payload": captured.payload,
    }
    complete = findings["status"] == "COMPLETE_CAPTURE" and findings["completed_requests"] == 1
    events = ([deepcopy(event) for event in findings["local_events"]
               if event["mechanism"] == "local_elapsed_budget_exceeded"] if complete else [])
    return {
        **withheld,
        "status": "COMPLETE_CAPTURE" if complete else "INCOMPLETE_CAPTURE",
        "binding_status": "MATCHED_SUPPLIED_ACQUISITION_BINDING_ONLY",
        "clock_scope": "SUPPLIED_COMMON_MONOTONIC_COORDINATE_NOT_VERIFIED",
        "common_clock_id": binding.common_clock_id,
        "observation": observation,
        "analyzer_scope": findings["scope"],
        "completed_requests": findings["completed_requests"],
        "unresolved_requests": deepcopy(findings["unresolved_requests"]),
        "rejected_evidence_ids": list(findings["rejected_evidence_ids"]),
        "timing_events": events,
    }
