"""Normalized, provenance-bearing operational evidence schema for read-only investigation."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from backend.probes.gateway import redact_evidence_excerpt

EvidenceSourceKind = Literal[
    "application_logs",
    "service_health",
    "timeseries_metrics",
    "distributed_traces",
    "deployment_config_change",
    "service_dependencies",
    "postgresql_observation",
    "resource_queue_metrics",
    "runtime_diagnostics",
]

EVIDENCE_SOURCE_KINDS: frozenset[str] = frozenset({
    "application_logs",
    "service_health",
    "timeseries_metrics",
    "distributed_traces",
    "deployment_config_change",
    "service_dependencies",
    "postgresql_observation",
    "resource_queue_metrics",
    "runtime_diagnostics",
})

AvailabilityState = Literal["OBSERVED", "MISSING", "UNAVAILABLE"]
FreshnessState = Literal["FRESH", "STALE", "MISSING", "UNAVAILABLE", "CORRUPTED"]

DEFAULT_FRESHNESS_SECONDS = 300
MAX_PAYLOAD_BYTES = 8192


def named_dependency_edges(value: object) -> set[tuple[str, str]]:
    """Read already-normalized edges without inventing service identities."""
    if not isinstance(value, (list, tuple)):
        return set()
    edges: set[tuple[str, str]] = set()
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        caller, callee = pair
        if (
            isinstance(caller, str) and isinstance(callee, str)
            and caller and callee and caller != callee
            and caller == caller.strip() and callee == callee.strip()
        ):
            edges.add((caller, callee))
    return edges


def _ensure_utc(ts: datetime) -> datetime:
    if not isinstance(ts, datetime) or ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError("evidence timestamps must be timezone-aware UTC datetimes")
    return ts.astimezone(UTC)


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _bounded_payload_bytes(payload: dict[str, Any]) -> bytes:
    """Canonical bytes within the normalized observation size limit.

    Before serialization bound the minimum number of tokens/characters in
    the diagnostic structure. This stops enormous accidental containers,
    long strings and recursive object graphs before the JSON encoder could
    materialize an unbounded representation. The actual UTF-8 length is the
    authoritative limit; the inexpensive walk is only a lower bound.
    """
    stack = [payload]
    remaining = MAX_PAYLOAD_BYTES
    while stack:
        value = stack.pop()
        remaining -= 1
        if isinstance(value, str):
            remaining -= len(value)
        elif isinstance(value, dict):
            if len(value) > remaining:
                raise ValueError("serialized evidence payload exceeds MAX_PAYLOAD_BYTES")
            for key, item in value.items():
                if isinstance(key, str):
                    remaining -= len(key)
                stack.append(item)
        elif isinstance(value, (list, tuple)):
            if len(value) > remaining:
                raise ValueError("serialized evidence payload exceeds MAX_PAYLOAD_BYTES")
            stack.extend(value)
        if remaining < len(stack):
            raise ValueError("serialized evidence payload exceeds MAX_PAYLOAD_BYTES")
    canonical = _canonical_json(payload).encode("utf-8")
    if len(canonical) > MAX_PAYLOAD_BYTES:
        raise ValueError("serialized evidence payload exceeds MAX_PAYLOAD_BYTES")
    return canonical


def _redact_nested(value: Any) -> tuple[Any, int]:
    """Recursively redact secrets from string fields without mutating structure."""
    if isinstance(value, str):
        redacted, hits = redact_evidence_excerpt(value, max_bytes=MAX_PAYLOAD_BYTES)
        return redacted, hits
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        total_hits = 0
        for k, v in value.items():
            rv, h = _redact_nested(v)
            out[str(k)] = rv
            total_hits += h
        return out, total_hits
    if isinstance(value, list):
        items = []
        total_hits = 0
        for item in value:
            ri, h = _redact_nested(item)
            items.append(ri)
            total_hits += h
        return items, total_hits
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite float in evidence payload")
    return value, 0


@dataclass(frozen=True)
class OperationalEvidenceRecord:
    """Immutable, provenance-bearing, integrity-hashed read-only observation."""

    evidence_id: str
    source_kind: EvidenceSourceKind
    target_service: str
    source_id: str
    source_version: str
    observed_at: datetime
    ingested_at: datetime
    availability: AvailabilityState
    payload: dict[str, Any]
    sha256: str
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS
    target_version: str | None = None
    redaction_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def verify_integrity(self) -> bool:
        """Verify SHA-256 matches the canonical serialized payload."""
        if not isinstance(self.payload, dict):
            return False
        try:
            canonical = _bounded_payload_bytes(self.payload)
        except (TypeError, ValueError, RecursionError, OverflowError):
            return False
        expected = hashlib.sha256(canonical).hexdigest()
        return expected == self.sha256

    def freshness(self, now: datetime | None = None) -> FreshnessState:
        """Classify freshness without ever treating missing/unavailable as negative evidence."""
        if not self.verify_integrity():
            return "CORRUPTED"
        if self.availability == "MISSING":
            return "MISSING"
        if self.availability == "UNAVAILABLE":
            return "UNAVAILABLE"
        ref = _ensure_utc(now if now is not None else datetime.now(UTC))
        obs = _ensure_utc(self.observed_at)
        age = ref - obs
        if age < timedelta(seconds=-5) or age > timedelta(seconds=self.freshness_window_seconds):
            return "STALE"
        return "FRESH"

    def age_seconds(self, now: datetime | None = None) -> float | None:
        ref = _ensure_utc(now if now is not None else datetime.now(UTC))
        obs = _ensure_utc(self.observed_at)
        delta = (ref - obs).total_seconds()
        return round(delta, 3) if math.isfinite(delta) else None


def build_evidence_record(
    *,
    source_kind: EvidenceSourceKind,
    target_service: str,
    source_id: str,
    payload: dict[str, Any],
    observed_at: datetime,
    source_version: str = "collector-v1",
    availability: AvailabilityState = "OBSERVED",
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
    target_version: str | None = None,
    evidence_id: str | None = None,
    ingested_at: datetime | None = None,
    metadata: dict[str, Any] | None = None,
) -> OperationalEvidenceRecord:
    """Construct an integrity-hashed, redacted operational evidence record."""
    if source_kind not in EVIDENCE_SOURCE_KINDS:
        raise ValueError(f"unsupported evidence source_kind: {source_kind!r}")
    if not isinstance(target_service, str) or not 1 <= len(target_service) <= 128:
        raise ValueError("invalid target_service")
    if not isinstance(source_id, str) or not 1 <= len(source_id) <= 128:
        raise ValueError("invalid source_id")
    if availability not in {"OBSERVED", "MISSING", "UNAVAILABLE"}:
        raise ValueError(f"invalid availability: {availability!r}")
    if type(freshness_window_seconds) is not int or not 1 <= freshness_window_seconds <= 86400:
        raise ValueError("freshness_window_seconds must be 1..86400")
    if not isinstance(payload, dict):
        raise ValueError("evidence payload must be a dict")

    obs_utc = _ensure_utc(observed_at)
    ing_utc = _ensure_utc(ingested_at if ingested_at is not None else datetime.now(UTC))
    try:
        redacted_payload, hits = _redact_nested(payload)
        canonical = _bounded_payload_bytes(redacted_payload)
    except RecursionError as exc:
        raise ValueError("evidence payload contains recursive or excessively nested data") from exc
    digest = hashlib.sha256(canonical).hexdigest()
    return OperationalEvidenceRecord(
        evidence_id=evidence_id or f"ev-{uuid4().hex[:12]}",
        source_kind=source_kind,
        target_service=target_service,
        source_id=source_id,
        source_version=source_version,
        observed_at=obs_utc,
        ingested_at=ing_utc,
        availability=availability,
        payload=redacted_payload,
        sha256=digest,
        freshness_window_seconds=freshness_window_seconds,
        target_version=target_version,
        redaction_count=hits,
        metadata=dict(metadata or {}),
    )
