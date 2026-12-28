"""TITAN OMEGA XIX: Genuine critical-branch qualification for security_ingest and optional A2A 1.0."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncpg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import ValidationError

from backend.models import A2ATask, Incident
from backend.schemas import IncidentCreate
from backend.security_ingest import (
    BackpressureError,
    FairTenantScheduler,
    IngestMetrics,
    SecurityEvent,
    SecurityEventV2,
    _check_quotas,
    _detect_version,
    _load_reader_keys,
    _verify_rows,
    canonical,
    checkpoint_backlog,
    commit_checkpoint,
    decode,
    enforce_retention,
    event_domain,
    ingest_concurrent_batches,
    ingest_with_receipt,
    read_events,
    read_events_from_checkpoint,
    read_late_events,
    source_health_summary,
    verify,
)
from backend.services import IdempotencyConflict, RateLimited, admit_incident
from backend.settings import get_settings


def _sign_event(priv: Ed25519PrivateKey, event: SecurityEvent | SecurityEventV2) -> tuple[bytes, bytes]:
    payload = canonical(event)
    sig = priv.sign(event_domain(event.version) + payload)
    return payload, sig


def _enrollment(priv: Ed25519PrivateKey, *, tenant="t1", source="src-1", kind="cloud", assets=("svc-a",)):
    return {
        "tenant": tenant,
        "source": source,
        "kind": kind,
        "assets": frozenset(assets),
        "public_key": priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw),
    }


def _tx_conn(**kwargs):
    class _Tx:
        def __init__(self, *_, **__):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    return SimpleNamespace(transaction=lambda *a, **kw: _Tx(*a, **kw), **kwargs)


def test_security_event_v2_validation_canonical_verify_and_decode():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    priv = Ed25519PrivateKey.generate()
    enr = _enrollment(priv, kind="cloud", assets=("cluster-1",))

    ev_v2 = SecurityEventV2(
        version=2, tenant="t1", source="src-1", event_id="ev-1", asset="cluster-1",
        kind="cloud", observed=now, action="iam_change", outcome="success",
        change_id="chg-9", principal_hash="ph-abc", cluster="prod-a", cpu_ratio=0.45,
    )
    payload, sig = _sign_event(priv, ev_v2)
    assert _detect_version(payload) == 2
    verified = verify(payload, sig, enr)
    assert verified == ev_v2

    # Non-sorted fallback JSON parser & bad version/size/signature rejection
    assert _detect_version(b'{"version":1,"a":2}') == 1
    with pytest.raises(ValueError, match="malformed json"):
        _detect_version(b"{bad")
    with pytest.raises(ValueError, match="unsupported event version"):
        _detect_version(b'{"version":9}')
    with pytest.raises(ValueError, match="unsupported event version"):
        event_domain(9)
    with pytest.raises(ValueError, match="invalid record size"):
        verify(b"", sig, enr)
    with pytest.raises(ValueError, match="untrusted event"):
        verify(payload, b"\x00" * 64, enr)
    with pytest.raises(ValueError, match="out-of-scope"):
        verify(payload, sig, _enrollment(priv, kind="cloud", assets=("other-asset",)))

    # SecurityEventV2 schema invariants
    with pytest.raises(ValidationError, match="UTC"):
        SecurityEventV2(
            version=2, tenant="t1", source="src-1", event_id="e1", asset="a",
            kind="cloud", observed=datetime(2026, 12, 28, 12, 0), action="audit", outcome="success",
        )
    with pytest.raises(ValidationError, match="action outside"):
        SecurityEventV2(
            version=2, tenant="t1", source="src-1", event_id="e2", asset="a",
            kind="cloud", observed=now, action="pod_exec", outcome="success",
        )
    with pytest.raises(ValidationError, match="incomplete flow"):
        SecurityEventV2(
            version=2, tenant="t1", source="src-1", event_id="e3", asset="a",
            kind="network", observed=now, action="flow", outcome="success", peer="b",
        )
    with pytest.raises(ValidationError, match="dependency identity"):
        SecurityEventV2(
            version=2, tenant="t1", source="src-1", event_id="e4", asset="a",
            kind="trace", observed=now, action="request", outcome="failure",
        )
    with pytest.raises(ValidationError, match="endpoint severity"):
        SecurityEventV2(
            version=2, tenant="t1", source="src-1", event_id="e5", asset="a",
            kind="endpoint", observed=now, action="alert", outcome="failure",
        )

    # Batch decode: valid, duplicate, future, stale, oversized
    line = sig.hex().encode("ascii") + b" " + payload
    decoded = decode(line + b"\n", enr, now)
    assert "ev-1" in decoded
    with pytest.raises(ValueError, match="duplicate, stale or future"):
        decode(line + b"\n" + line, enr, now)
    with pytest.raises(ValueError, match="duplicate, stale or future"):
        decode(line, enr, now - timedelta(seconds=10))
    with pytest.raises(ValueError, match="duplicate, stale or future"):
        decode(line, enr, now + timedelta(hours=25))
    with pytest.raises(ValueError, match="invalid batch size"):
        decode(b"", enr, now)
    with pytest.raises(ValueError, match="invalid record"):
        decode(b"short-line", enr, now)


def test_ingest_metrics_and_fair_tenant_scheduler():
    metrics = IngestMetrics()
    assert metrics.snapshot()["p50_ms"] is None
    metrics.record(accepted=2, replayed=1, late=1, elapsed_ms=1.5)
    metrics.record(accepted=1, replayed=0, late=0, elapsed_ms=4.0)
    snap = metrics.snapshot()
    assert snap["accepted_events"] == 3 and snap["p95_ms"] is not None

    with pytest.raises(ValueError, match="scheduler bounds"):
        FairTenantScheduler(max_queue_per_tenant=5, max_total_queued=2)
    sched = FairTenantScheduler(max_queue_per_tenant=2, max_total_queued=3)
    assert sched.dequeue() is None
    assert sched.depth() == 0
    sched.enqueue("t1", "a1")
    sched.enqueue("t1", "a2")
    sched.enqueue("t2", "b1")
    with pytest.raises(BackpressureError, match="global scheduler queue full"):
        sched.enqueue("t3", "c1")
    assert sched.depth("t1") == 2 and sched.depth() == 3
    # Round-robin fairness alternates t1 -> t2 -> t1
    assert sched.dequeue() == ("t1", "a1")
    assert sched.dequeue() == ("t2", "b1")
    assert sched.dequeue() == ("t1", "a2")
    assert sched.dequeue() is None
    sched.enqueue("t1", "x1")
    sched.enqueue("t1", "x2")
    with pytest.raises(BackpressureError, match="tenant queue full"):
        sched.enqueue("t1", "x3")


@pytest.mark.asyncio
async def test_security_ingest_receipt_quotas_replay_and_concurrent():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    priv = Ed25519PrivateKey.generate()
    enr = _enrollment(priv, kind="metric", assets=("svc-a",))
    ev = SecurityEvent(
        version=1, tenant="t1", source="src-1", event_id="m1", asset="svc-a",
        kind="metric", observed=now - timedelta(seconds=600), action="degradation", outcome="failure",
    )
    payload, sig = _sign_event(priv, ev)
    raw = sig.hex().encode("ascii") + b" " + payload + b"\n"

    # Undefined quota table is ignored safely; exceeded quotas fail closed.
    conn_uq = _tx_conn(fetchrow=AsyncMock(side_effect=asyncpg.UndefinedTableError("quota")))
    await _check_quotas(conn_uq, "t1", 1, 10, now)
    conn_q = _tx_conn(
        fetchrow=AsyncMock(side_effect=[
            {"max_events": 10, "max_bytes": 1000, "max_events_per_minute": 5},
            {"cnt": 10, "sz": 0},
        ]),
        fetchval=AsyncMock(return_value=0),
    )
    with pytest.raises(BackpressureError, match="event storage quota"):
        await _check_quotas(conn_q, "t1", 1, 10, now)
    conn_qb = _tx_conn(
        fetchrow=AsyncMock(side_effect=[
            {"max_events": 100, "max_bytes": 10, "max_events_per_minute": 5},
            {"cnt": 1, "sz": 10},
        ]),
        fetchval=AsyncMock(return_value=0),
    )
    with pytest.raises(BackpressureError, match="byte storage quota"):
        await _check_quotas(conn_qb, "t1", 1, 10, now)
    conn_qr = _tx_conn(
        fetchrow=AsyncMock(side_effect=[
            {"max_events": 100, "max_bytes": 1000, "max_events_per_minute": 2},
            {"cnt": 1, "sz": 10},
        ]),
        fetchval=AsyncMock(return_value=2),
    )
    with pytest.raises(BackpressureError, match="rate quota"):
        await _check_quotas(conn_qr, "t1", 1, 10, now)

    # Full replay path increments replayed_events; source unavailable increments rejected_batches.
    metrics = IngestMetrics()
    conn_unavail = _tx_conn(fetchrow=AsyncMock(return_value=None))
    with pytest.raises(PermissionError, match="source unavailable"):
        await ingest_with_receipt(conn_unavail, "t1", "src-1", raw, metrics=metrics)
    assert metrics.rejected_batches == 1

    conn_replay = _tx_conn(
        fetchrow=AsyncMock(side_effect=[{**enr, "now": now}, None]),
        execute=AsyncMock(),
        fetch=AsyncMock(side_effect=[[], [{"event_id": "m1", "payload": payload}]]),
    )
    rep = await ingest_with_receipt(conn_replay, "t1", "src-1", raw, metrics=metrics)
    assert rep["status"] == "replayed" and rep["replayed"] == 1
    assert metrics.replayed_events == 1

    # Conflicting event identity rejects fail-closed
    conn_conf = _tx_conn(
        fetchrow=AsyncMock(side_effect=[{**enr, "now": now}, None]),
        execute=AsyncMock(),
        fetch=AsyncMock(side_effect=[[], [{"event_id": "m1", "payload": b"tampered"}]]),
    )
    with pytest.raises(ValueError, match="conflicting event identity"):
        await ingest_with_receipt(conn_conf, "t1", "src-1", raw, metrics=metrics)

    # Happy path insert + concurrent batch wrapper validation
    conn_ok = _tx_conn(
        fetchrow=AsyncMock(side_effect=[{**enr, "now": now}, None]),
        execute=AsyncMock(),
        fetch=AsyncMock(return_value=[{"event_id": "m1", "late_arrival": True}]),
    )
    class _PoolCtx:
        async def __aenter__(self):
            return conn_ok
        async def __aexit__(self, *_):
            return False
    pool = SimpleNamespace(acquire=lambda: _PoolCtx())
    with pytest.raises(ValueError, match="max_concurrency"):
        await ingest_concurrent_batches(pool, [], max_concurrency=0)
    receipts = await ingest_concurrent_batches(pool, [("t1", "src-1", raw)], max_concurrency=2, metrics=metrics)
    assert receipts[0]["accepted"] == 1 and receipts[0]["late_arriving"] == 1


@pytest.mark.asyncio
async def test_security_ingest_readers_checkpoints_health_and_retention():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    priv = Ed25519PrivateKey.generate()
    enr = _enrollment(priv, kind="metric", assets=("svc-a",))
    ev = SecurityEvent(
        version=1, tenant="t1", source="src-1", event_id="m1", asset="svc-a",
        kind="metric", observed=now - timedelta(minutes=2), action="degradation", outcome="failure",
    )
    payload, sig = _sign_event(priv, ev)
    row = {
        "seq": 5, "source": "src-1", "event_id": "m1", "observed": ev.observed,
        "received": now - timedelta(minutes=1), "payload": payload, "signature": sig,
    }
    assert len(_verify_rows([row], {"src-1": enr})) == 1
    with pytest.raises(ValueError, match="invalid event index"):
        _verify_rows([{**row, "event_id": "wrong"}], {"src-1": enr})

    # _load_reader_keys empty fails closed
    with pytest.raises(PermissionError, match="missing or excessive"):
        await _load_reader_keys(_tx_conn(fetch=AsyncMock(return_value=[])), "t1")

    # read_events & read_late_events overflow checks
    with pytest.raises(ValueError, match="invalid window"):
        await read_events(_tx_conn(), "t1", now, now)
    conn_r = _tx_conn(fetch=AsyncMock(side_effect=[[enr], [row]]))
    got = await read_events(conn_r, "t1", now - timedelta(hours=1), now, limit=10)
    assert len(got) == 1
    conn_ov = _tx_conn(fetch=AsyncMock(side_effect=[[enr], [row, row]]))
    with pytest.raises(OverflowError, match="incomplete window"):
        await read_events(conn_ov, "t1", now - timedelta(hours=1), now, limit=1)

    with pytest.raises(ValueError, match="late-arrival"):
        await read_late_events(_tx_conn(), "t1", received_since=now, received_until=now)
    conn_l = _tx_conn(fetch=AsyncMock(side_effect=[[enr], [row]]))
    assert len(await read_late_events(conn_l, "t1", received_since=now - timedelta(hours=1), received_until=now)) == 1

    # read_events_from_checkpoint with safe_lag_ms + commit_checkpoint regression + backlog
    with pytest.raises(ValueError, match="replay bounds"):
        await read_events_from_checkpoint(_tx_conn(), "t1", "c1", safe_lag_ms=-1)
    conn_cp = _tx_conn(
        fetch=AsyncMock(side_effect=[[enr], [row]]),
        fetchval=AsyncMock(return_value=now),
        fetchrow=AsyncMock(return_value={"last_observed": ev.observed, "last_source": "src-1",
                                         "last_event_id": "m0", "last_seq": 2, "events_processed": 2}),
    )
    evs, cursor = await read_events_from_checkpoint(conn_cp, "t1", "c1", safe_lag_ms=200)
    assert len(evs) == 1 and cursor["last_seq"] == 5

    with pytest.raises(ValueError, match="mismatch"):
        await commit_checkpoint(_tx_conn(), "t2", "c1", cursor)
    with pytest.raises(ValueError, match="non-monotonic"):
        await commit_checkpoint(_tx_conn(fetchrow=AsyncMock(return_value=None)), "t1", "c1", cursor)
    committed = await commit_checkpoint(
        _tx_conn(fetchrow=AsyncMock(return_value={
            "last_observed": ev.observed, "last_source": "src-1", "last_event_id": "m1",
            "last_seq": 5, "events_processed": 3, "watermark": now,
        })),
        "t1", "c1", cursor,
    )
    assert committed["events_processed"] == 3

    bl = await checkpoint_backlog(
        _tx_conn(fetchrow=AsyncMock(return_value={"pending_events": 4, "oldest_pending_age_ms": 250.5})),
        "t1", "c1",
    )
    assert bl == {"pending_events": 4, "oldest_pending_age_ms": 250.5}

    # source_health_summary classifies DISABLED, NEVER_SEEN, STALE, LAGGING, HEALTHY
    health_rows = [
        {"source": "s0", "kind": "metric", "enabled": False, "trust_tier": None, "last_received": None,
         "last_observed": None, "max_lag_seconds": 0, "accepted_events": 0, "replayed_events": 0,
         "late_events": 0, "quarantined_batches": 0, "now": now},
        {"source": "s1", "kind": "metric", "enabled": True, "trust_tier": "verified", "last_received": None,
         "last_observed": None, "max_lag_seconds": 0, "accepted_events": 0, "replayed_events": 0,
         "late_events": 0, "quarantined_batches": 0, "now": now},
        {"source": "s2", "kind": "metric", "enabled": True, "trust_tier": "verified",
         "last_received": now - timedelta(seconds=1200), "last_observed": now, "max_lag_seconds": 10,
         "accepted_events": 5, "replayed_events": 1, "late_events": 0, "quarantined_batches": 0, "now": now},
        {"source": "s3", "kind": "metric", "enabled": True, "trust_tier": "verified",
         "last_received": now - timedelta(seconds=5), "last_observed": now, "max_lag_seconds": 600,
         "accepted_events": 5, "replayed_events": 0, "late_events": 2, "quarantined_batches": 0, "now": now},
        {"source": "s4", "kind": "metric", "enabled": True, "trust_tier": "verified",
         "last_received": now - timedelta(seconds=5), "last_observed": now, "max_lag_seconds": 12,
         "accepted_events": 5, "replayed_events": 0, "late_events": 0, "quarantined_batches": 0, "now": now},
    ]
    hs = await source_health_summary(_tx_conn(fetch=AsyncMock(return_value=health_rows)), "t1")
    assert [h["status"] for h in hs] == ["DISABLED", "NEVER_SEEN", "STALE", "LAGGING", "HEALTHY"]

    # enforce_retention preserves legally held rows and archives/purges unheld rows.
    with pytest.raises(ValueError, match="retention days"):
        await enforce_retention(_tx_conn(fetchval=AsyncMock(return_value=0)), "t1", now=now)
    old_t = now - timedelta(days=120)
    holds = [{"hold_id": "h1", "source": "src-1", "asset": "svc-hold", "since": None, "until": None}]
    expired = [
        {"source": "src-1", "event_id": "keep", "observed": old_t, "received": old_t,
         "payload": json.dumps({"asset": "svc-hold"}).encode(), "digest": b"1"},
        {"source": "src-1", "event_id": "drop", "observed": old_t, "received": old_t,
         "payload": json.dumps({"asset": "svc-free"}).encode(), "digest": b"2"},
    ]
    conn_ret = _tx_conn(
        fetchval=AsyncMock(return_value=90),
        fetch=AsyncMock(side_effect=[holds, expired]),
        execute=AsyncMock(),
        executemany=AsyncMock(),
    )
    ret = await enforce_retention(conn_ret, "t1", now=now, archive_id="arch-xix")
    assert ret["purged"] == 1 and ret["held_skipped"] == 1 and ret["archive_id"] == "arch-xix"
    assert ret["archive_sha256"] == hashlib.sha256(hashlib.sha256(expired[1]["payload"]).digest()).hexdigest()


@pytest.mark.asyncio
async def test_a2a_protocol_intent_card_admit_and_cancel_paths(sessions_fixture, monkeypatch):
    pytest.importorskip("a2a")
    from a2a.types import a2a_pb2 as wire
    from a2a.utils.errors import ContentTypeNotSupportedError, InvalidParamsError, TaskNotFoundError

    from backend.a2a_protocol import (
        OpsBlazeHandler,
        PeerContext,
        card_document,
        data_part,
        intent,
        peer,
    )
    from backend.a2a_protocol import (
        uuid as canonical_uuid,
    )
    from backend.a2a_tasks import HEALTH, admit_task, run_admitted_investigation

    settings = get_settings()
    monkeypatch.setattr(settings, "a2a_enabled", True)
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "a2a_revision", "rev-xix")
    monkeypatch.setattr(settings, "a2a_url", "http://localhost:8000/a2a")
    card = card_document(settings)
    assert card["name"] == "OpsBlaze" and len(card["skills"]) == 3

    pctx = PeerContext().build(SimpleNamespace(state=SimpleNamespace(a2a_peer=("t1", "oh")), headers={"a2a-version": "1.0"}))
    assert peer(SimpleNamespace(tenant="t1"), pctx) == ("t1", "oh")
    with pytest.raises(TaskNotFoundError):
        peer(SimpleNamespace(tenant="t2"), pctx)
    with pytest.raises(InvalidParamsError):
        canonical_uuid("not-a-uuid")
    with pytest.raises(InvalidParamsError):
        canonical_uuid("00000000-0000-0000-0000-000000000000".upper().replace("0", "A"))

    good_msg = wire.Message(
        message_id="msg-1", role=wire.ROLE_USER,
        parts=[data_part({"skill": HEALTH, "sourceId": "prom-1"})],
    )
    assert intent(good_msg) == (HEALTH, "sourceId", "prom-1")
    with pytest.raises(ContentTypeNotSupportedError):
        intent(wire.Message(message_id="msg-t", role=wire.ROLE_USER, parts=[wire.Part(text="hi")]))
    with pytest.raises(InvalidParamsError):
        intent(wire.Message(message_id="msg-b", role=wire.ROLE_USER, parts=[data_part({"skill": HEALTH, "sourceId": "bad/id"})]))
    with pytest.raises(InvalidParamsError):
        intent(wire.Message(message_id="msg-k", role=wire.ROLE_USER, parts=[data_part({"skill": "unknown", "x": "y"})]))

    # run_admitted_investigation fails closed when disabled or unlinked
    async with sessions_fixture() as s:
        inc = await admit_incident(s, "t1", "idem-a2a-xix-1", IncidentCreate(target_id="checkout"))
    monkeypatch.setattr(settings, "a2a_enabled", False)
    async with sessions_fixture() as s:
        assert await run_admitted_investigation(sessions_fixture, s, inc) == "ABSTAINED"
    monkeypatch.setattr(settings, "a2a_enabled", True)
    async with sessions_fixture() as s:
        assert await run_admitted_investigation(sessions_fixture, s, inc) == "ABSTAINED"

    # Active task cancellation moves to CANCEL_REQUESTED (and idempotent repeat succeeds)
    monkeypatch.setattr("backend.a2a_protocol.get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as s, s.begin():
        t_act = A2ATask(
            id=uuid4(), tenant_id="t1", owner="oh", message_id="act-1",
            skill="investigate-incident", resource="checkout", binding="rev1",
            incident_id=inc.id, created_at=datetime.now(UTC),
        )
        s.add(t_act)
        row_inc = await s.get(Incident, inc.id)
        row_inc.status_projection = "INVESTIGATING"
    handler = OpsBlazeHandler()
    cancelled = await handler.on_cancel_task(wire.CancelTaskRequest(id=str(t_act.id)), pctx)
    assert cancelled.id == str(t_act.id)
    # Repeat cancellation returns cleanly without error
    assert (await handler.on_cancel_task(wire.CancelTaskRequest(id=str(t_act.id)), pctx)).id == str(t_act.id)

    # admit_task idempotency conflict and rate-limit check (shim PG advisory lock in SQLite test only)
    async with sessions_fixture() as s:
        with pytest.raises(IdempotencyConflict):
            await admit_task(s, "t1", "oh", "act-1", HEALTH, "prom-1", settings)
    async with sessions_fixture() as s:
        raw_conn = await (await s.connection()).get_raw_connection()
        await raw_conn.driver_connection.create_function("pg_advisory_xact_lock", 1, lambda _k: 1)
        await s.rollback()
        monkeypatch.setattr("backend.a2a_tasks.latest_summary", AsyncMock(return_value=SimpleNamespace(snapshot_sha256="f" * 64)))
        monkeypatch.setattr(settings, "admission_limit_per_minute", 2)
        tid = await admit_task(s, "t1", "oh", "hlth-1", HEALTH, "prom-1", settings)
        assert tid is not None
        with pytest.raises(RateLimited):
            await admit_task(s, "t1", "oh", "hlth-2", HEALTH, "prom-1", settings)
