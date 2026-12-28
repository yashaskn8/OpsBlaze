"""Read signed security records from enrolled exporters, without effect authority."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import asyncpg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.engine import make_url

from backend.postgres_transport import postgres_tls_options

_IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$"
Identifier = Annotated[str, Field(pattern=_IDENTIFIER_PATTERN)]
Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
Ratio = Annotated[float, Field(ge=0.0, le=1.0)]
DOMAIN = b"opsblaze-security-event-v1\x00"
DOMAIN_V2 = b"opsblaze-security-event-v2\x00"
MAX_BYTES = 1024 * 1024
DEFAULT_LATE_THRESHOLD_SECONDS = 300
ACTIONS = {
    "network": {"flow"},
    "dns": {"query"},
    "firewall": {"allow", "deny"},
    "identity": {"login", "privilege"},
    "endpoint": {"alert"},
    "metric": {"degradation"},
    "log": {"error"},
    "trace": {"request"},
}
ACTIONS_V2 = {
    "network": {"flow", "alert", "ddos_signal"},
    "dns": {"query", "nxdomain", "tunnel_signal"},
    "firewall": {"allow", "deny", "rate_limit"},
    "identity": {"login", "privilege", "token_revoke", "mfa_challenge"},
    "endpoint": {"alert", "process_anomaly", "file_integrity"},
    "metric": {"degradation", "saturation", "recovery"},
    "log": {"error", "audit", "config_change"},
    "trace": {"request", "dependency_timeout"},
    "cloud": {"audit", "iam_change", "config_change", "policy_violation"},
    "kubernetes": {"audit", "pod_exec", "rbac_change", "deployment_change"},
}


class BackpressureError(RuntimeError):
    """Raised fail-closed when tenant storage or rate quotas are exceeded."""


class SecurityEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)
    version: Literal[1]
    tenant: Identifier
    source: Identifier
    event_id: Identifier
    asset: Identifier
    kind: Literal["network", "dns", "firewall", "identity", "endpoint", "metric", "log", "trace"]
    observed: datetime
    action: Identifier
    outcome: Literal["success", "failure", "unknown"]
    peer: Identifier | None = None
    bytes_sent: Count | None = None
    connections: Count | None = None
    latency_ms: float | None = Field(default=None, ge=0, le=3600000)
    loss_ratio: float | None = Field(default=None, ge=0, le=1)
    severity: int | None = Field(default=None, ge=0, le=10)

    @model_validator(mode="after")
    def consistent(self):
        if self.observed.tzinfo is None or self.observed.utcoffset() != timedelta(0):
            raise ValueError("UTC timestamp required")
        if self.action not in ACTIONS[self.kind]:
            raise ValueError("action outside source scope")
        if self.kind == "network" and (not self.peer or all(v is None for v in (
                self.bytes_sent, self.connections, self.latency_ms, self.loss_ratio))):
            raise ValueError("incomplete flow")
        if self.kind == "trace" and not self.peer:
            raise ValueError("trace requires dependency identity")
        if self.kind == "endpoint" and self.severity is None:
            raise ValueError("missing endpoint severity")
        if self.kind != "network" and any(v is not None for v in (
                self.bytes_sent, self.connections, self.latency_ms, self.loss_ratio)):
            raise ValueError("unexpected flow attributes")
        if self.kind != "endpoint" and self.severity is not None:
            raise ValueError("unexpected severity")
        return self


class SecurityEventV2(BaseModel):
    """Version 2 normalized pseudonymous event with cloud, K8s, change and capacity telemetry."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)
    version: Literal[2]
    tenant: Identifier
    source: Identifier
    event_id: Identifier
    asset: Identifier
    kind: Literal[
        "network", "dns", "firewall", "identity", "endpoint",
        "metric", "log", "trace", "cloud", "kubernetes",
    ]
    observed: datetime
    action: Identifier
    outcome: Literal["success", "failure", "unknown"]
    peer: Identifier | None = None
    bytes_sent: Count | None = None
    connections: Count | None = None
    packets_per_second: Count | None = None
    bytes_dropped: Count | None = None
    latency_ms: float | None = Field(default=None, ge=0, le=3600000)
    loss_ratio: Ratio | None = None
    severity: int | None = Field(default=None, ge=0, le=10)
    protocol: Identifier | None = None
    status_code: int | None = Field(default=None, ge=0, le=999)
    change_id: Identifier | None = None
    principal_hash: Identifier | None = None
    cluster: Identifier | None = None
    namespace: Identifier | None = None
    cpu_ratio: Ratio | None = None
    memory_ratio: Ratio | None = None
    disk_ratio: Ratio | None = None
    queue_depth: Count | None = None
    error_rate: Ratio | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.observed.tzinfo is None or self.observed.utcoffset() != timedelta(0):
            raise ValueError("UTC timestamp required")
        if self.action not in ACTIONS_V2[self.kind]:
            raise ValueError("action outside source scope")
        if self.kind == "network" and (not self.peer or all(v is None for v in (
                self.bytes_sent, self.connections, self.latency_ms, self.loss_ratio,
                self.packets_per_second, self.bytes_dropped))):
            raise ValueError("incomplete flow")
        if self.kind != "network" and any(v is not None for v in (self.packets_per_second, self.bytes_dropped)):
            raise ValueError("unexpected network mitigation measurements")
        if self.kind == "trace" and not self.peer:
            raise ValueError("trace requires dependency identity")
        if self.kind == "endpoint" and self.severity is None:
            raise ValueError("missing endpoint severity")
        return self


AnySecurityEvent = SecurityEvent | SecurityEventV2


def event_domain(version: int) -> bytes:
    if version == 1:
        return DOMAIN
    if version == 2:
        return DOMAIN_V2
    raise ValueError("unsupported event version")


_V1_SORTED_FIELDS = tuple(sorted(SecurityEvent.model_fields))
_V2_SORTED_FIELDS = tuple(sorted(SecurityEventV2.model_fields))


def canonical(event: AnySecurityEvent) -> bytes:
    fields = _V1_SORTED_FIELDS if event.version == 1 else _V2_SORTED_FIELDS
    raw = event.__dict__
    out = {}
    for name in fields:
        val = raw.get(name)
        if val is not None:
            out[name] = val.isoformat().replace("+00:00", "Z") if name == "observed" else val
    return json.dumps(out, separators=(",", ":")).encode()


def _detect_version(payload: bytes) -> int:
    # Fast-path for canonical payloads (sorted keys, no whitespace); fall back to json.loads
    if payload.endswith(b'"version":1}'):
        return 1
    if payload.endswith(b'"version":2}'):
        return 2
    try:
        parsed = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("malformed json payload") from None
    if not isinstance(parsed, dict) or parsed.get("version") not in (1, 2):
        raise ValueError("unsupported event version")
    return int(parsed["version"])


def verify(
    payload: bytes,
    signature: bytes,
    enrollment,
    *,
    public_key: Ed25519PublicKey | None = None,
) -> AnySecurityEvent:
    if not 0 < len(payload) <= 2048 or len(signature) != 64:
        raise ValueError("invalid record size")
    version = _detect_version(payload)
    domain = event_domain(version)
    key = public_key or Ed25519PublicKey.from_public_bytes(enrollment["public_key"])
    try:
        key.verify(signature, domain + payload)
    except InvalidSignature:
        raise ValueError("untrusted event") from None
    model_cls = SecurityEvent if version == 1 else SecurityEventV2
    event = model_cls.model_validate_json(payload)
    if (canonical(event) != payload or event.tenant != enrollment["tenant"]
            or event.source != enrollment["source"] or event.kind != enrollment["kind"]
            or event.asset not in enrollment["assets"]):
        raise ValueError("noncanonical or out-of-scope event")
    return event


def decode(raw: bytes, enrollment, now: datetime):
    if not 0 < len(raw) <= MAX_BYTES or raw.count(b"\n") > 500:
        raise ValueError("invalid batch size")
    lines = raw.removesuffix(b"\n").split(b"\n")
    if len(lines) > 500:
        raise ValueError("batch count exceeded")
    key = Ed25519PublicKey.from_public_bytes(enrollment["public_key"])
    min_observed = now - timedelta(hours=24)
    events = {}
    for line in lines:
        if len(line) > 2177 or line[128:129] != b" ":
            raise ValueError("invalid record")
        signature, payload = bytes.fromhex(line[:128].decode("ascii")), line[129:]
        event = verify(payload, signature, enrollment, public_key=key)
        if event.event_id in events or not min_observed <= event.observed <= now:
            raise ValueError("duplicate, stale or future event")
        events[event.event_id] = (event.observed, payload, signature)
    return events


class _Replay(Exception):
    """Signal a complete replay to the transaction boundary."""

    def __init__(self, receipt: dict):
        super().__init__("replay")
        self.receipt = receipt


@dataclass
class IngestMetrics:
    """Bounded in-memory operational telemetry for ingestion and processing."""

    accepted_events: int = 0
    replayed_events: int = 0
    late_events: int = 0
    rejected_batches: int = 0
    backpressured_batches: int = 0
    _latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=2048))

    def record(self, *, accepted: int, replayed: int, late: int, elapsed_ms: float) -> None:
        self.accepted_events += accepted
        self.replayed_events += replayed
        self.late_events += late
        self._latencies_ms.append(float(elapsed_ms))

    def snapshot(self) -> dict:
        lats = sorted(self._latencies_ms)
        n = len(lats)

        def pct(q: float) -> float | None:
            if not n:
                return None
            return round(lats[min(n - 1, max(0, int(q * n) - 1))], 3)

        return {
            "accepted_events": self.accepted_events,
            "replayed_events": self.replayed_events,
            "late_events": self.late_events,
            "rejected_batches": self.rejected_batches,
            "backpressured_batches": self.backpressured_batches,
            "samples": n,
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
            "p99_ms": pct(0.99),
        }


class FairTenantScheduler:
    """Deficit round-robin scheduler preventing noisy tenants from starving peers."""

    def __init__(self, *, max_queue_per_tenant: int = 256, max_total_queued: int = 4096, quantum: int = 1):
        if max_queue_per_tenant < 1 or max_total_queued < max_queue_per_tenant or quantum < 1:
            raise ValueError("invalid scheduler bounds")
        self.max_queue_per_tenant = max_queue_per_tenant
        self.max_total_queued = max_total_queued
        self.quantum = quantum
        self._queues: dict[str, deque] = {}
        self._order: deque[str] = deque()
        self._total = 0

    def enqueue(self, tenant: str, item) -> None:
        if self._total >= self.max_total_queued:
            raise BackpressureError("global scheduler queue full")
        q = self._queues.get(tenant)
        if q is None:
            q = deque()
            self._queues[tenant] = q
            self._order.append(tenant)
        if len(q) >= self.max_queue_per_tenant:
            raise BackpressureError(f"tenant queue full: {tenant}")
        q.append(item)
        self._total += 1

    def dequeue(self) -> tuple[str, object] | None:
        while self._order:
            tenant = self._order.popleft()
            q = self._queues.get(tenant)
            if not q:
                self._queues.pop(tenant, None)
                continue
            item = q.popleft()
            self._total -= 1
            if q:
                self._order.append(tenant)
            else:
                self._queues.pop(tenant, None)
            return tenant, item
        return None

    def depth(self, tenant: str | None = None) -> int:
        if tenant is None:
            return self._total
        return len(self._queues.get(tenant, ()))


async def ingest(conn, tenant, source, raw) -> int:
    receipt = await ingest_with_receipt(conn, tenant, source, raw)
    return int(receipt["accepted"])


async def ingest_with_receipt(
    conn,
    tenant: str,
    source: str,
    raw: bytes,
    *,
    late_threshold_seconds: int = DEFAULT_LATE_THRESHOLD_SECONDS,
    metrics: IngestMetrics | None = None,
) -> dict:
    """Ingest signed events atomically and return a durable acknowledgment receipt."""
    started = time.perf_counter()
    try:
        receipt = await _ingest(conn, tenant, source, raw, late_threshold_seconds=late_threshold_seconds)
    except _Replay as replay:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if metrics is not None:
            metrics.record(accepted=0, replayed=replay.receipt["replayed"], late=0, elapsed_ms=elapsed_ms)
        return replay.receipt
    except BackpressureError:
        if metrics is not None:
            metrics.backpressured_batches += 1
        raise
    except Exception:
        if metrics is not None:
            metrics.rejected_batches += 1
        raise
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if metrics is not None:
        metrics.record(
            accepted=receipt["accepted"],
            replayed=receipt["replayed"],
            late=receipt["late_arriving"],
            elapsed_ms=elapsed_ms,
        )
    return receipt


async def _check_quotas(conn, tenant: str, incoming_count: int, incoming_bytes: int, now: datetime) -> None:
    try:
        quota = await conn.fetchrow(
            "SELECT max_events, max_bytes, max_events_per_minute FROM titan_ingest.quota WHERE tenant=$1",
            tenant,
        )
    except asyncpg.UndefinedTableError:
        return
    if quota is None:
        return
    totals = await conn.fetchrow(
        "SELECT count(*) AS cnt, coalesce(sum(octet_length(payload)), 0) AS sz "
        "FROM titan_ingest.event WHERE tenant=$1",
        tenant,
    )
    if totals["cnt"] + incoming_count > quota["max_events"]:
        raise BackpressureError("tenant event storage quota exceeded")
    if totals["sz"] + incoming_bytes > quota["max_bytes"]:
        raise BackpressureError("tenant byte storage quota exceeded")
    recent = await conn.fetchval(
        "SELECT count(*) FROM titan_ingest.event WHERE tenant=$1 AND received >= $2",
        tenant, now - timedelta(minutes=1),
    )
    if recent + incoming_count > quota["max_events_per_minute"]:
        raise BackpressureError("tenant ingestion rate quota exceeded")


async def _ingest(conn, tenant, source, raw, *, late_threshold_seconds: int = DEFAULT_LATE_THRESHOLD_SECONDS):
    """Return durable receipt. Replaying identical signed events is safe."""
    async with asyncio.timeout(12), conn.transaction():
        enrollment = await conn.fetchrow("""
            SELECT *, clock_timestamp() AS now FROM titan_ingest.source
            WHERE tenant=$1 AND source=$2 AND enabled AND writer=session_user
        """, tenant, source)
        if enrollment is None:
            raise PermissionError("source unavailable")
        now: datetime = enrollment["now"]
        scope = dict(enrollment)
        scope["assets"] = frozenset(scope["assets"])
        events = await asyncio.to_thread(decode, raw, scope, now)
        ids = sorted(events)
        times, bodies, signatures = zip(*(events[i] for i in ids), strict=True)
        incoming_bytes = sum(len(b) for b in bodies)
        await _check_quotas(conn, tenant, len(ids), incoming_bytes, now)

        late_flags = [
            (now - obs).total_seconds() > late_threshold_seconds
            for obs in times
        ]
        max_lag = max(max(0.0, (now - obs).total_seconds()) for obs in times)
        digest = hashlib.sha256(b"".join(hashlib.sha256(events[i][1]).digest() for i in ids)).digest()
        key_pin = hashlib.sha256(enrollment["public_key"]).digest()
        await conn.execute("""INSERT INTO titan_ingest.batch(tenant,source,digest,key_pin)
            VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""", tenant, source, digest, key_pin)
        inserted = await conn.fetch("""
            INSERT INTO titan_ingest.event(tenant,source,digest,event_id,observed,payload,signature,received,late_arrival)
            SELECT $1,$2,$3,id,obs,body,sig,$9,late
            FROM unnest($4::text[], $5::timestamptz[], $6::bytea[], $7::bytea[], $8::boolean[])
                 AS t(id,obs,body,sig,late)
            ON CONFLICT DO NOTHING RETURNING event_id, late_arrival
        """, tenant, source, digest, ids, times, bodies, signatures, late_flags, now)
        if len(inserted) != len(ids):
            stored = await conn.fetch("""SELECT event_id, payload FROM titan_ingest.event
                WHERE tenant=$1 AND source=$2 AND event_id=ANY($3::text[])""", tenant, source, ids)
            if len(stored) != len(ids) or any(events[row["event_id"]][1] != row["payload"] for row in stored):
                raise ValueError("conflicting event identity")
        accepted = len(inserted)
        replayed = len(ids) - accepted
        late_inserted = sum(1 for row in inserted if row["late_arrival"])
        receipt = {
            "tenant": tenant,
            "source": source,
            "batch_digest": digest.hex(),
            "key_pin": key_pin.hex(),
            "accepted": accepted,
            "replayed": replayed,
            "late_arriving": late_inserted,
            "received_at": now.isoformat(),
            "min_observed": min(times).isoformat(),
            "max_observed": max(times).isoformat(),
            "max_lag_seconds": round(max_lag, 3),
            "status": "accepted" if accepted else "replayed",
        }
        if not inserted:
            # The same identities may arrive regrouped in many different batches.
            # Roll back unused metadata without requiring DELETE privileges.
            raise _Replay(receipt)
        # Update source health if writer has privileges on source_health.
        try:
            async with conn.transaction():
                await conn.execute("""
                    INSERT INTO titan_ingest.source_health
                        (tenant,source,last_received,last_observed,max_lag_seconds,
                         accepted_events,replayed_events,late_events,updated_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$3)
                    ON CONFLICT (tenant,source) DO UPDATE SET
                        last_received = EXCLUDED.last_received,
                        last_observed = GREATEST(COALESCE(titan_ingest.source_health.last_observed, EXCLUDED.last_observed),
                                                 EXCLUDED.last_observed),
                        max_lag_seconds = GREATEST(titan_ingest.source_health.max_lag_seconds, EXCLUDED.max_lag_seconds),
                        accepted_events = titan_ingest.source_health.accepted_events + EXCLUDED.accepted_events,
                        replayed_events = titan_ingest.source_health.replayed_events + EXCLUDED.replayed_events,
                        late_events = titan_ingest.source_health.late_events + EXCLUDED.late_events,
                        updated_at = EXCLUDED.updated_at
                """, tenant, source, now, max(times), max_lag, accepted, replayed, late_inserted)
        except (asyncpg.InsufficientPrivilegeError, asyncpg.UndefinedTableError):
            pass
        return receipt


async def _load_reader_keys(conn, tenant: str) -> dict[str, dict]:
    sources = await conn.fetch("""SELECT * FROM titan_ingest.source
        WHERE tenant=$1 AND enabled AND reader=session_user LIMIT 101""", tenant)
    if not sources or len(sources) > 100:
        raise PermissionError("missing or excessive enrollment")
    keys = {r["source"]: dict(r) for r in sources}
    for enrollment in keys.values():
        enrollment["assets"] = frozenset(enrollment["assets"])
    return keys


def _verify_rows(rows, keys: dict[str, dict]) -> list[AnySecurityEvent]:
    pub_keys = {
        src: Ed25519PublicKey.from_public_bytes(enr["public_key"])
        for src, enr in keys.items()
    }
    result = []
    for row in rows:
        src = row["source"]
        event = verify(row["payload"], row["signature"], keys[src], public_key=pub_keys[src])
        if (event.event_id, event.observed) != (row["event_id"], row["observed"]):
            raise ValueError("invalid event index")
        result.append(event)
    return result


async def ingest_concurrent_batches(
    pool,
    batches: list[tuple[str, str, bytes]],
    *,
    max_concurrency: int = 4,
    late_threshold_seconds: int = DEFAULT_LATE_THRESHOLD_SECONDS,
    metrics: IngestMetrics | None = None,
) -> list[dict]:
    """Ingest bounded batches concurrently across an asyncpg connection pool.

    Preserves per-batch PostgreSQL atomicity, tenant isolation, and full receipt accounting.
    """
    if not 1 <= max_concurrency <= 32:
        raise ValueError("invalid max_concurrency")
    sem = asyncio.Semaphore(max_concurrency)

    async def _one(tenant: str, source: str, raw: bytes) -> dict:
        async with sem, pool.acquire() as conn:
            return await ingest_with_receipt(
                conn,
                tenant,
                source,
                raw,
                late_threshold_seconds=late_threshold_seconds,
                metrics=metrics,
            )

    return list(await asyncio.gather(*(_one(t, s, r) for t, s, r in batches)))


async def read_events(conn, tenant, since, until, limit=5000):
    if not 1 <= limit <= 10000 or not timedelta(0) < until - since <= timedelta(days=1):
        raise ValueError("invalid window")
    async with asyncio.timeout(12), conn.transaction(readonly=True, isolation="repeatable_read"):
        keys = await _load_reader_keys(conn, tenant)
        rows = await conn.fetch("""SELECT source,event_id,observed,payload,signature FROM titan_ingest.event
            WHERE tenant=$1 AND observed >= $2 AND observed < $3 AND source=ANY($4::text[])
            ORDER BY observed,source,event_id LIMIT $5""", tenant, since, until, list(keys), limit + 1)
        if len(rows) > limit:
            raise OverflowError("incomplete window")
    return await asyncio.to_thread(_verify_rows, rows, keys)


async def read_events_receipt_bounded(
    conn,
    tenant: str,
    since: datetime,
    until: datetime,
    *,
    received_before: datetime,
    limit: int = 5000,
) -> tuple[list[AnySecurityEvent], dict]:
    """Read currently visible signed rows, bounded by observation and stored receipt clocks.

    This is an opt-in retrospective projection, not proof of historical commit
    availability. The stored received time is captured before insertion; the
    current authorized enrollment and retained rows may differ from the past.
    No empty-source completeness or known-zero claim follows from this read.
    """
    if (
        not all(
            isinstance(value, datetime) and value.utcoffset() == timedelta(0)
            for value in (since, until, received_before)
        )
        or not 1 <= limit <= 10000
        or not timedelta(0) < until - since <= timedelta(days=1)
    ):
        raise ValueError("invalid receipt-bounded window")
    async with asyncio.timeout(12), conn.transaction(readonly=True, isolation="repeatable_read"):
        keys = await _load_reader_keys(conn, tenant)
        rows = await conn.fetch("""
            SELECT source,event_id,observed,received,payload,signature FROM titan_ingest.event
            WHERE tenant=$1 AND observed >= $2 AND observed < $3
              AND received < $4 AND source=ANY($5::text[])
            ORDER BY observed,source,event_id LIMIT $6
        """, tenant, since, until, received_before, list(keys), limit + 1)
        if len(rows) > limit:
            raise OverflowError("incomplete receipt-bounded window")
    if any(row["received"] < row["observed"] for row in rows):
        raise ValueError("invalid stored receipt chronology")
    events = await asyncio.to_thread(_verify_rows, rows, keys)
    return events, {
        "received_times": [row["received"] for row in rows],
        "received_before": received_before,
        "observation_window": (since, until),
        "clock_basis": "stored_receipt_time_current_visibility",
        "historical_commit_availability_verified": False,
        "receipt_provenance_verified": False,
        "sampling_completeness_verified": False,
        "effect_authorized": False,
    }


async def read_events_from_checkpoint(
    conn,
    tenant: str,
    consumer: str,
    *,
    until: datetime | None = None,
    limit: int = 5000,
    max_span: timedelta = timedelta(days=1),
    safe_lag_ms: int = 0,
) -> tuple[list[AnySecurityEvent], dict | None]:
    """Replay the eligible prefix of currently visible, authorized rows in sequence order.

    The first poll intentionally excludes observations older than max_span; after
    a checkpoint, late observations are not excluded by a lower observation bound.
    Do not advance the sequence cursor past a visible row deferred by either cutoff.
    A future poll may admit it. Head-of-line deferral is intentional rather than
    skipping an earlier event. A bounded safe_lag is a heuristic only: a BIGSERIAL
    is assigned before commit, so a slow unseen writer or a changed enrollment
    can still introduce earlier rows. This is not a zero-loss commit-order proof.
    """
    if not 1 <= limit <= 10000 or not timedelta(0) < max_span <= timedelta(days=7) or safe_lag_ms < 0:
        raise ValueError("invalid replay bounds")
    if until is not None:
        if not isinstance(until, datetime) or until.utcoffset() is None:
            raise ValueError("aware replay cutoff required")
        until = until.astimezone(UTC)
    async with asyncio.timeout(12), conn.transaction(readonly=True, isolation="repeatable_read"):
        keys = await _load_reader_keys(conn, tenant)
        now = until or await conn.fetchval("SELECT clock_timestamp()")
        received_cutoff = (
            await conn.fetchval("SELECT clock_timestamp()") - timedelta(milliseconds=safe_lag_ms)
            if safe_lag_ms > 0
            else None
        )
        cp = await conn.fetchrow(
            "SELECT last_observed, last_source, last_event_id, last_seq, events_processed "
            "FROM titan_ingest.checkpoint WHERE tenant=$1 AND consumer=$2",
            tenant, consumer,
        )
        last_seq = int(cp["last_seq"]) if cp is not None else 0
        if cp is None:
            since = now - max_span
            rows = await conn.fetch("""
                SELECT seq,source,event_id,observed,received,payload,signature FROM titan_ingest.event
                WHERE tenant=$1 AND observed >= $2 AND source=ANY($3::text[])
                ORDER BY seq ASC LIMIT $4
            """, tenant, since, list(keys), limit + 1)
        else:
            rows = await conn.fetch("""
                SELECT seq,source,event_id,observed,received,payload,signature FROM titan_ingest.event
                WHERE tenant=$1 AND seq > $2 AND source=ANY($3::text[])
                ORDER BY seq ASC LIMIT $4
            """, tenant, last_seq, list(keys), limit + 1)
    # Filtering by temporary cutoff before ORDER BY seq is unsafe: a higher
    # eligible seq could outrun an earlier deferred row and permanently skip it.
    # BIGSERIAL supplies an ordinary default, not a uniqueness constraint.
    # Reject ambiguous visible sequence values (including the lookahead) before
    # processing a page; a scalar seq cursor cannot safely split equal values.
    previous_visible = last_seq
    for row in rows:
        seq = row["seq"]
        if type(seq) is not int or not previous_visible < seq <= 2**63 - 1:
            raise ValueError("invalid or duplicate visible event sequence")
        if row["received"] < row["observed"]:
            raise ValueError("invalid stored receipt chronology")
        previous_visible = seq
    prefix = []
    blocked_by_cutoff = False
    for row in rows:
        if row["observed"] >= now or (received_cutoff is not None and row["received"] > received_cutoff):
            blocked_by_cutoff = True
            break
        prefix.append(row)
    has_more = len(prefix) > limit
    page = prefix[:limit]
    events = await asyncio.to_thread(_verify_rows, page, keys)
    if not page:
        return [], None
    last = page[-1]
    cursor = {
        "tenant": tenant,
        "consumer": consumer,
        "last_seq": int(last["seq"]),
        "previous_seq": last_seq,
        "last_observed": last["observed"],
        "last_source": last["source"],
        "last_event_id": last["event_id"],
        "last_received": last["received"],
        "first_received": page[0]["received"],
        "received_times": [row["received"] for row in page],
        "watermark": now,
        "batch_count": len(page),
        "has_more": has_more,
        "blocked_by_cutoff": blocked_by_cutoff,
    }
    return events, cursor


async def commit_checkpoint(conn, tenant: str, consumer: str, cursor: dict) -> dict:
    """Compare-and-swap progress; a terminal-identity retry does not double-count.

    A cursor from an overlapping, stale page must be reread. Matching the
    terminal sequence and observation identity is idempotent, not a signed
    cursor receipt. This guards checkpoint accounting, not downstream exactly-once
    effects or hidden writes.
    """
    if cursor["tenant"] != tenant or cursor["consumer"] != consumer:
        raise ValueError("checkpoint tenant/consumer mismatch")
    previous_seq = cursor.get("previous_seq")
    last_seq = cursor.get("last_seq")
    batch_count = cursor.get("batch_count")
    if (
        type(previous_seq) is not int or type(last_seq) is not int
        or type(batch_count) is not int or not 0 <= previous_seq < last_seq <= 2**63 - 1
        or not 1 <= batch_count <= min(10000, last_seq - previous_seq)
        or not all(
            isinstance(cursor.get(field), datetime) and cursor[field].utcoffset() == timedelta(0)
            for field in ("last_observed", "last_received", "watermark")
        )
        or cursor["last_received"] < cursor["last_observed"]
        or cursor["last_observed"] >= cursor["watermark"]
    ):
        raise ValueError("invalid checkpoint cursor")
    args = (
        tenant, consumer, cursor["last_observed"], cursor["last_source"],
        cursor["last_event_id"], cursor["last_received"], last_seq,
        cursor["watermark"], batch_count, previous_seq,
    )
    async with asyncio.timeout(10), conn.transaction():
        if previous_seq == 0:
            row = await conn.fetchrow("""
                INSERT INTO titan_ingest.checkpoint
                    (tenant,consumer,last_observed,last_source,last_event_id,
                     last_received,last_seq,watermark,events_processed,updated_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,clock_timestamp())
                ON CONFLICT (tenant,consumer) DO UPDATE SET
                    last_observed = EXCLUDED.last_observed,
                    last_source = EXCLUDED.last_source,
                    last_event_id = EXCLUDED.last_event_id,
                    last_received = EXCLUDED.last_received,
                    last_seq = EXCLUDED.last_seq,
                    watermark = CASE WHEN EXCLUDED.last_seq > titan_ingest.checkpoint.last_seq
                        THEN GREATEST(titan_ingest.checkpoint.watermark, EXCLUDED.watermark)
                        ELSE titan_ingest.checkpoint.watermark END,
                    events_processed = CASE WHEN EXCLUDED.last_seq > titan_ingest.checkpoint.last_seq
                        THEN titan_ingest.checkpoint.events_processed + EXCLUDED.events_processed
                        ELSE titan_ingest.checkpoint.events_processed END,
                    updated_at = CASE WHEN EXCLUDED.last_seq > titan_ingest.checkpoint.last_seq
                        THEN clock_timestamp() ELSE titan_ingest.checkpoint.updated_at END
                WHERE (
                    EXCLUDED.last_seq > titan_ingest.checkpoint.last_seq
                    AND titan_ingest.checkpoint.last_seq = $10::bigint
                ) OR (
                    EXCLUDED.last_seq = titan_ingest.checkpoint.last_seq
                    AND EXCLUDED.last_observed = titan_ingest.checkpoint.last_observed
                    AND EXCLUDED.last_source = titan_ingest.checkpoint.last_source
                    AND EXCLUDED.last_event_id = titan_ingest.checkpoint.last_event_id
                    AND EXCLUDED.last_received = titan_ingest.checkpoint.last_received
                )
                RETURNING last_observed, last_source, last_event_id, last_seq, events_processed, watermark
            """, *args)
        else:
            row = await conn.fetchrow("""
                UPDATE titan_ingest.checkpoint SET
                    last_observed = $3,
                    last_source = $4,
                    last_event_id = $5,
                    last_received = $6,
                    last_seq = $7,
                    watermark = CASE WHEN $7 > last_seq THEN GREATEST(watermark,$8) ELSE watermark END,
                    events_processed = CASE WHEN $7 > last_seq THEN events_processed + $9 ELSE events_processed END,
                    updated_at = CASE WHEN $7 > last_seq THEN clock_timestamp() ELSE updated_at END
                WHERE tenant=$1 AND consumer=$2 AND (
                    ($7 > last_seq AND last_seq = $10::bigint)
                    OR ($7 = last_seq AND last_observed=$3 AND last_source=$4
                        AND last_event_id=$5 AND last_received=$6)
                )
                RETURNING last_observed, last_source, last_event_id, last_seq, events_processed, watermark
            """, *args)
        if row is None:
            raise ValueError("non-monotonic checkpoint regression rejected")
        return {
            "tenant": tenant,
            "consumer": consumer,
            "last_seq": int(row["last_seq"]),
            "last_observed": row["last_observed"].isoformat(),
            "last_source": row["last_source"],
            "last_event_id": row["last_event_id"],
            "events_processed": int(row["events_processed"]),
            "watermark": row["watermark"].isoformat(),
        }


async def checkpoint_backlog(conn, tenant: str, consumer: str) -> dict:
    """Measure exact uncheckpointed backlog count and oldest pending event age."""
    row = await conn.fetchrow("""
        WITH cp AS (
            SELECT COALESCE((
                SELECT last_seq FROM titan_ingest.checkpoint WHERE tenant=$1 AND consumer=$2
            ), 0) AS last_seq
        )
        SELECT
            count(*) AS pending_events,
            EXTRACT(EPOCH FROM (clock_timestamp() - min(e.received))) * 1000.0 AS oldest_pending_age_ms
        FROM titan_ingest.event e, cp
        WHERE e.tenant=$1 AND e.seq > cp.last_seq
    """, tenant, consumer)
    return {
        "pending_events": int(row["pending_events"] or 0),
        "oldest_pending_age_ms": round(max(0.0, float(row["oldest_pending_age_ms"] or 0.0)), 3),
    }


async def read_late_events(conn, tenant: str, *, received_since: datetime, received_until: datetime, limit: int = 5000):
    """Query late-arriving observations by processing time so watermark advances never drop them."""
    if not 1 <= limit <= 10000 or not timedelta(0) < received_until - received_since <= timedelta(days=1):
        raise ValueError("invalid late-arrival window")
    async with asyncio.timeout(12), conn.transaction(readonly=True, isolation="repeatable_read"):
        keys = await _load_reader_keys(conn, tenant)
        rows = await conn.fetch("""
            SELECT source,event_id,observed,payload,signature FROM titan_ingest.event
            WHERE tenant=$1 AND late_arrival AND received >= $2 AND received < $3 AND source=ANY($4::text[])
            ORDER BY received,source,event_id LIMIT $5
        """, tenant, received_since, received_until, list(keys), limit + 1)
        if len(rows) > limit:
            raise OverflowError("incomplete late-arrival window")
    return await asyncio.to_thread(_verify_rows, rows, keys)


async def source_health_summary(conn, tenant: str, *, stale_after_seconds: int = 900) -> list[dict]:
    """Return read-only source health and freshness posture for enrolled sources."""
    async with asyncio.timeout(10), conn.transaction(readonly=True):
        rows = await conn.fetch("""
            SELECT s.source, s.kind, s.enabled,
                   h.trust_tier, h.last_received, h.last_observed, h.max_lag_seconds,
                   COALESCE(h.accepted_events, 0) AS accepted_events,
                   COALESCE(h.replayed_events, 0) AS replayed_events,
                   COALESCE(h.late_events, 0) AS late_events,
                   COALESCE(h.quarantined_batches, 0) AS quarantined_batches,
                   clock_timestamp() AS now
            FROM titan_ingest.source s
            LEFT JOIN titan_ingest.source_health h
              ON (h.tenant, h.source) = (s.tenant, s.source)
            WHERE s.tenant=$1
            ORDER BY s.source
        """, tenant)
    summary = []
    for r in rows:
        now = r["now"]
        last_rx = r["last_received"]
        silence = None if last_rx is None else max(0.0, (now - last_rx).total_seconds())
        if not r["enabled"]:
            status = "DISABLED"
        elif last_rx is None:
            status = "NEVER_SEEN"
        elif silence is not None and silence > stale_after_seconds:
            status = "STALE"
        elif (r["max_lag_seconds"] or 0.0) > DEFAULT_LATE_THRESHOLD_SECONDS:
            status = "LAGGING"
        else:
            status = "HEALTHY"
        summary.append({
            "source": r["source"],
            "kind": r["kind"],
            "trust_tier": r["trust_tier"] or "verified",
            "status": status,
            "silence_seconds": None if silence is None else round(silence, 2),
            "max_lag_seconds": round(float(r["max_lag_seconds"] or 0.0), 3),
            "accepted_events": int(r["accepted_events"]),
            "replayed_events": int(r["replayed_events"]),
            "late_events": int(r["late_events"]),
            "quarantined_batches": int(r["quarantined_batches"]),
        })
    return summary


def _retention_asset(payload: bytes) -> str | None:
    """Resolve a stored asset only when its JSON identity is unambiguous.

    Expiry pruning cannot infer that corrupt or missing asset metadata excludes
    an otherwise applicable hold. Duplicate object keys also defeat exact
    identity; never select the first or last conflicting value.
    """
    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("ambiguous retained record identity")
            obj[key] = value
        return obj

    try:
        record = json.loads(payload, object_pairs_hook=unique_object)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    asset = record.get("asset")
    return asset if isinstance(asset, str) and re.fullmatch(_IDENTIFIER_PATTERN, asset) else None


async def enforce_retention(
    conn,
    tenant: str,
    *,
    now: datetime | None = None,
    retention_days: int | None = None,
    archive_id: str | None = None,
) -> dict:
    """Archive digest and prune expired events while strictly preserving legally held records.

    Must run under the schema owner / retention principal (not exporter or analyst roles).
    """
    async with asyncio.timeout(30), conn.transaction():
        ref_now = now or await conn.fetchval("SELECT clock_timestamp()")
        if retention_days is None:
            q_days = await conn.fetchval("SELECT retention_days FROM titan_ingest.quota WHERE tenant=$1", tenant)
            retention_days = int(q_days) if q_days is not None else 90
        if not 1 <= retention_days <= 3650:
            raise ValueError("invalid retention days")
        cutoff = ref_now - timedelta(days=retention_days)
        holds = await conn.fetch(
            "SELECT hold_id, source, asset, since, until FROM titan_ingest.legal_hold "
            "WHERE tenant=$1 AND active",
            tenant,
        )
        expired = await conn.fetch("""
            SELECT source, event_id, observed, received, payload, digest
            FROM titan_ingest.event
            WHERE tenant=$1 AND received < $2
            ORDER BY observed, source, event_id
        """, tenant, cutoff)

        def hold_status(row) -> tuple[bool, bool]:
            # Check source and half-open observation time first. Unknown asset
            # identity preserves only rows that a scoped hold could cover.
            possible = [
                h for h in holds
                if (h["source"] is None or h["source"] == row["source"])
                and (h["since"] is None or row["observed"] >= h["since"])
                and (h["until"] is None or row["observed"] < h["until"])
            ]
            if not possible:
                return False, False
            if any(h["asset"] is None for h in possible):
                return True, False
            parsed_asset = _retention_asset(row["payload"])
            if parsed_asset is None:
                # Retain for review, rather than silently equating unknown
                # identity with a definite different asset.
                return True, True
            return any(parsed_asset == h["asset"] for h in possible), False

        purge_rows = []
        held_skipped = 0
        unresolved_asset_hold_skipped = 0
        for row in expired:
            held, unresolved = hold_status(row)
            if held:
                held_skipped += 1
                unresolved_asset_hold_skipped += int(unresolved)
            else:
                purge_rows.append(row)

        hasher = hashlib.sha256()
        total_bytes = 0
        for row in purge_rows:
            hasher.update(hashlib.sha256(row["payload"]).digest())
            total_bytes += len(row["payload"])
        archive_sha = hasher.digest()
        aid = archive_id or f"arch-{int(ref_now.timestamp())}-{archive_sha.hex()[:12]}"

        if purge_rows:
            win_start = min(r["observed"] for r in purge_rows)
            win_end = max(r["observed"] for r in purge_rows)
            await conn.execute("""
                INSERT INTO titan_ingest.archive_receipt
                    (tenant,archive_id,window_start,window_end,event_count,payload_bytes,held_skipped,archive_sha256)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
            """, tenant, aid, win_start, win_end, len(purge_rows), total_bytes, held_skipped, archive_sha)
            await conn.executemany(
                "DELETE FROM titan_ingest.event WHERE tenant=$1 AND source=$2 AND event_id=$3",
                [(tenant, r["source"], r["event_id"]) for r in purge_rows],
            )
            # Prune orphaned batches that no longer have any referencing events.
            await conn.execute("""
                DELETE FROM titan_ingest.batch b
                WHERE b.tenant=$1 AND b.received < $2
                  AND NOT EXISTS (
                      SELECT 1 FROM titan_ingest.event e
                      WHERE (e.tenant, e.source, e.digest) = (b.tenant, b.source, b.digest)
                  )
            """, tenant, cutoff)

        return {
            "tenant": tenant,
            "cutoff": cutoff.isoformat(),
            "retention_days": retention_days,
            "expired_examined": len(expired),
            "purged": len(purge_rows),
            "held_skipped": held_skipped,
            "unresolved_asset_hold_skipped": unresolved_asset_hold_skipped,
            "payload_bytes_archived": total_bytes,
            "archive_id": aid if purge_rows else None,
            "archive_sha256": archive_sha.hex() if purge_rows else None,
        }


async def connect():
    url = make_url(os.environ["OPSBLAZE_SECURITY_DATABASE_URL"])
    options = postgres_tls_options(url)
    if not options.get("ssl"):
        raise ValueError("private-CA PostgreSQL verification required")
    return await asyncpg.connect(**url.translate_connect_args(username="user"), **options,
                                 command_timeout=10, timeout=5)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant")
    parser.add_argument("source")
    parser.add_argument("--receipt", action="store_true", help="emit full durable acknowledgment JSON")
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    conn = await connect()
    try:
        if args.receipt:
            print(json.dumps(await ingest_with_receipt(conn, args.tenant, args.source, raw)))
        else:
            print(json.dumps({"inserted": await ingest(conn, args.tenant, args.source, raw)}))
    finally:
        await conn.close(timeout=3)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (ValueError, PermissionError, BackpressureError, KeyError, asyncpg.PostgresError, OSError):
        sys.exit("security batch rejected")
