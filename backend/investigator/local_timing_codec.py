"""Intact canonical local timing evidence; no runtime admission or authority.

This codec only accepts an already authorized request-trace-v1 observation and
its independently retained binding. Historical decoding verifies the exact
normalized observation; every current replay separately enforces freshness.
The full normalized payload is retained, never a compressed causal certificate
or a substitute for the existing native evidence/probe registry.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any

from backend.investigator.evidence_model import OperationalEvidenceRecord
from backend.investigator.local_timing_receipt import (
    LocalTraceBinding,
    admit_bound_local_trace,
    export_local_timing_observation,
)

LOCAL_TRACE_SCHEMA = "opsblaze.local-trace-observation/1"
MAX_LOCAL_TRACE_BYTES = 16_384
_OBSERVATION_KEYS = frozenset({
    "evidence_id", "source_kind", "source_id", "source_version",
    "target_service", "target_version", "observed_at", "ingested_at",
    "freshness_window_seconds", "availability", "redaction_count",
    "payload_sha256", "payload", "metadata",
})


def _canonical(document: dict[str, Any]) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _object_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate local trace JSON field")
        obj[key] = value
    return obj


def _reject_constant(_value):
    raise ValueError("nonfinite local trace JSON value")


def _stamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid local trace timestamp")
    stamp = datetime.fromisoformat(value)
    # The published normalized collector always canonicalizes clocks to UTC.
    if stamp.utcoffset() != timedelta(0) or stamp.isoformat() != value:
        raise ValueError("noncanonical local trace UTC timestamp")
    return stamp


def _trace_payload_shape(payload: Any) -> bool:
    return (type(payload) is dict and set(payload) == {"spans"}
            and type(payload["spans"]) is list and 1 <= len(payload["spans"]) <= 64)


def encode_local_trace_record(
    record: OperationalEvidenceRecord, *, binding: LocalTraceBinding, now: datetime,
) -> bytes:
    """Validate a current observation and retain the intact canonical envelope.

    An incomplete but independently bound capture may be stored as evidence;
    it never supplies a complete timing claim. Arbitrary metadata is not part
    of request-trace-v1 and will not be silently discarded.
    """
    if not isinstance(record, OperationalEvidenceRecord) or record.metadata != {}:
        raise ValueError("unsupported local trace record metadata")
    if not _trace_payload_shape(record.payload):
        raise ValueError("invalid normalized request-trace-v1 payload shape")
    if type(record.redaction_count) is not int or record.redaction_count < 0:
        raise ValueError("invalid local trace redaction count")
    result = export_local_timing_observation(record, binding=binding, now=now)
    if result["status"] == "ABSTAIN":
        raise ValueError("local trace is not admitted: " + result["reason"])
    observation = {**result["observation"], "metadata": {}}
    _stamp(observation["observed_at"])
    _stamp(observation["ingested_at"])
    raw = _canonical({"schema": LOCAL_TRACE_SCHEMA, "common_clock_id": binding.common_clock_id,
                      "observation": observation})
    if len(raw) > MAX_LOCAL_TRACE_BYTES:
        raise ValueError("local trace exceeds canonical receipt size")
    return raw


def decode_local_trace_record(
    raw: bytes, *, binding: LocalTraceBinding,
) -> OperationalEvidenceRecord:
    """Read original normalized evidence, not a current-timing determination.

    The supplied binding must still be independently retained by the caller;
    it cannot be recovered as an authority from the bytes being decoded.
    """
    if not isinstance(binding, LocalTraceBinding):
        raise ValueError("independent local trace binding is required")
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_LOCAL_TRACE_BYTES:
        raise ValueError("invalid local trace receipt size")
    try:
        document = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_object_pairs, parse_constant=_reject_constant,
        )
        if (type(document) is not dict or set(document) != {"schema", "common_clock_id", "observation"}
                or document["schema"] != LOCAL_TRACE_SCHEMA
                or document["common_clock_id"] != binding.common_clock_id
                or _canonical(document) != raw):
            raise ValueError("invalid or noncanonical local trace receipt")
        o = document["observation"]
        if (type(o) is not dict or set(o) != _OBSERVATION_KEYS or o["metadata"] != {}
                or not _trace_payload_shape(o["payload"])
                or type(o["redaction_count"]) is not int or o["redaction_count"] < 0):
            raise ValueError("invalid local trace observation envelope")
        record = OperationalEvidenceRecord(
            evidence_id=o["evidence_id"], source_kind=o["source_kind"],
            source_id=o["source_id"], source_version=o["source_version"],
            target_service=o["target_service"], target_version=o["target_version"],
            observed_at=_stamp(o["observed_at"]), ingested_at=_stamp(o["ingested_at"]),
            freshness_window_seconds=o["freshness_window_seconds"],
            availability=o["availability"], payload=o["payload"], sha256=o["payload_sha256"],
            redaction_count=o["redaction_count"], metadata={},
        )
        # A historically admitted capture had to be intact and fresh at ingest.
        # This validates the normalized schema/binding and both clocks without
        # returning, or caching, a claim that it is currently fresh.
        # Admission against the captured ingest clock is a historical
        # envelope check only. No timing result is evaluated or returned here.
        record = admit_bound_local_trace(record, binding=binding, now=record.ingested_at)
    except (UnicodeError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError("invalid local trace receipt or independent binding") from exc
    return record


def replay_stored_local_timing_observation(
    raw: bytes, *, binding: LocalTraceBinding, now: datetime,
) -> dict[str, Any]:
    """Replay the original admitted trace against the explicitly current clock."""
    captured = decode_local_trace_record(raw, binding=binding)
    return export_local_timing_observation(captured, binding=binding, now=now)
