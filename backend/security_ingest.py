"""Read signed security records from enrolled exporters, without effect authority."""

import argparse
import asyncio
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta
from typing import Annotated, Literal

import asyncpg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.engine import make_url

from backend.postgres_transport import postgres_tls_options

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")]
Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
DOMAIN = b"opsblaze-security-event-v1\x00"
MAX_BYTES = 1024 * 1024
ACTIONS = {"network": {"flow"}, "dns": {"query"}, "firewall": {"allow", "deny"},
           "identity": {"login", "privilege"}, "endpoint": {"alert"}, "metric": {"degradation"},
           "log": {"error"}, "trace": {"request"}}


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


def canonical(event: SecurityEvent) -> bytes:
    return json.dumps(event.model_dump(mode="json", exclude_none=True),
                      sort_keys=True, separators=(",", ":")).encode()


def verify(payload, signature, enrollment):
    if not 0 < len(payload) <= 2048 or len(signature) != 64:
        raise ValueError("invalid record size")
    try:
        Ed25519PublicKey.from_public_bytes(enrollment["public_key"]).verify(signature, DOMAIN + payload)
    except InvalidSignature:
        raise ValueError("untrusted event") from None
    event = SecurityEvent.model_validate_json(payload)
    if (canonical(event) != payload or event.tenant != enrollment["tenant"]
            or event.source != enrollment["source"] or event.kind != enrollment["kind"]
            or event.asset not in enrollment["assets"]):
        raise ValueError("noncanonical or out-of-scope event")
    return event


def decode(raw: bytes, enrollment, now):
    if not 0 < len(raw) <= MAX_BYTES or raw.count(b"\n") > 500:
        raise ValueError("invalid batch size")
    lines = raw.removesuffix(b"\n").split(b"\n")
    if len(lines) > 500:
        raise ValueError("batch count exceeded")
    events = {}
    for line in lines:
        if len(line) > 2177 or line[128:129] != b" ":
            raise ValueError("invalid record")
        signature, payload = bytes.fromhex(line[:128].decode("ascii")), line[129:]
        event = verify(payload, signature, enrollment)
        if event.event_id in events or not now - timedelta(hours=24) <= event.observed <= now:
            raise ValueError("duplicate, stale or future event")
        events[event.event_id] = (event.observed, payload, signature)
    return events


class _Replay(Exception):
    """Signal a complete replay to the transaction boundary."""


async def ingest(conn, tenant, source, raw):
    try:
        return await _ingest(conn, tenant, source, raw)
    except _Replay:
        return 0


async def _ingest(conn, tenant, source, raw):
    """Return newly inserted count. Replaying identical signed events is safe."""
    async with asyncio.timeout(12), conn.transaction():
        enrollment = await conn.fetchrow("""
            SELECT *, clock_timestamp() AS now FROM titan_ingest.source
            WHERE tenant=$1 AND source=$2 AND enabled AND writer=session_user
        """, tenant, source)
        if enrollment is None:
            raise PermissionError("source unavailable")
        scope = dict(enrollment)
        scope["assets"] = frozenset(scope["assets"])
        events = await asyncio.to_thread(decode, raw, scope, enrollment["now"])
        ids = sorted(events)
        digest = hashlib.sha256(b"".join(hashlib.sha256(events[i][1]).digest() for i in ids)).digest()
        await conn.execute("""INSERT INTO titan_ingest.batch(tenant,source,digest,key_pin)
            VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""", tenant, source, digest,
                           hashlib.sha256(enrollment["public_key"]).digest())
        times, bodies, signatures = zip(*(events[i] for i in ids))
        inserted = await conn.fetch("""
            INSERT INTO titan_ingest.event(tenant,source,digest,event_id,observed,payload,signature)
            SELECT $1,$2,$3,* FROM unnest($4::text[], $5::timestamptz[], $6::bytea[], $7::bytea[])
            ON CONFLICT DO NOTHING RETURNING event_id
        """, tenant, source, digest, ids, times, bodies, signatures)
        if len(inserted) != len(ids):
            stored = await conn.fetch("""SELECT event_id, payload FROM titan_ingest.event
                WHERE tenant=$1 AND source=$2 AND event_id=ANY($3::text[])""", tenant, source, ids)
            if len(stored) != len(ids) or any(events[row["event_id"]][1] != row["payload"] for row in stored):
                raise ValueError("conflicting event identity")
        if not inserted:
            # The same identities may arrive regrouped in many different batches.
            # Roll back unused metadata without requiring DELETE privileges.
            raise _Replay()
        return len(inserted)


async def read_events(conn, tenant, since, until, limit=5000):
    if not 1 <= limit <= 10000 or not timedelta(0) < until - since <= timedelta(days=1):
        raise ValueError("invalid window")
    async with asyncio.timeout(12), conn.transaction(readonly=True, isolation="repeatable_read"):
        sources = await conn.fetch("""SELECT * FROM titan_ingest.source
            WHERE tenant=$1 AND enabled AND reader=session_user LIMIT 101""", tenant)
        if not sources or len(sources) > 100:
            raise PermissionError("missing or excessive enrollment")
        keys = {r["source"]: dict(r) for r in sources}
        for enrollment in keys.values():
            enrollment["assets"] = frozenset(enrollment["assets"])
        rows = await conn.fetch("""SELECT source,event_id,observed,payload,signature FROM titan_ingest.event
            WHERE tenant=$1 AND observed >= $2 AND observed < $3 AND source=ANY($4::text[])
            ORDER BY observed,source,event_id LIMIT $5""", tenant, since, until, list(keys), limit + 1)
        if len(rows) > limit:
            raise OverflowError("incomplete window")

    def recheck():
        result = []
        for row in rows:
            event = verify(row["payload"], row["signature"], keys[row["source"]])
            if (event.event_id, event.observed) != (row["event_id"], row["observed"]):
                raise ValueError("invalid event index")
            result.append(event)
        return result
    return await asyncio.to_thread(recheck)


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
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    conn = await connect()
    try:
        print(json.dumps({"inserted": await ingest(conn, args.tenant, args.source, raw)}))
    finally:
        await conn.close(timeout=3)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (ValueError, PermissionError, KeyError, asyncpg.PostgresError, OSError):
        sys.exit("security batch rejected")
