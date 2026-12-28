"""Ownership regressions for the optional PostgreSQL wake-up path; no network I/O."""

import asyncio
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy.engine import make_url

from backend import events


class Connection:
    def __init__(self, add_listener=None, close=None):
        self.add_listener = add_listener or AsyncMock()
        self.close = close or AsyncMock()
        self.terminated = False

    def is_closed(self):
        return self.terminated

    def add_termination_listener(self, callback):
        self.on_terminate = callback

    def terminate(self):
        self.terminated = True


def install_connector(monkeypatch, connect):
    import asyncpg

    monkeypatch.setattr(asyncpg, "connect", connect)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["connect", "listen"])
async def test_cancel_stream_start_leaves_no_connection_or_subscription(monkeypatch, stage):
    started = asyncio.Event()

    async def pending(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    conn = Connection(add_listener=pending if stage == "listen" else None)
    connect = AsyncMock(side_effect=pending) if stage == "connect" else AsyncMock(return_value=conn)
    install_connector(monkeypatch, connect)
    notifier = events._PGEventNotifier()
    monkeypatch.setattr(events, "_loop_notifier", lambda: notifier)
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), url=make_url("postgresql+asyncpg://local/test"))
    sessions = SimpleNamespace(kw={"bind": bind})
    async with aclosing(events.stream_incident_events(
        sessions, "tenant", UUID(int=1), 0, AsyncMock(return_value=False),
    )) as stream:
        first_frame = asyncio.create_task(anext(stream))
        await asyncio.wait_for(started.wait(), 1)
        first_frame.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_frame
    assert notifier._subscribers == {}
    assert notifier._total == 0
    assert notifier._conn is None and notifier._dsn is None
    assert conn.terminated == (stage == "listen")


@pytest.mark.asyncio
async def test_failed_listener_installation_falls_back_and_reconnects(monkeypatch):
    faulty = Connection(add_listener=AsyncMock(side_effect=ConnectionError("LISTEN unavailable")))
    ready = Connection()
    connect = AsyncMock(side_effect=[faulty, ready])
    install_connector(monkeypatch, connect)
    notifier = events._PGEventNotifier()
    async with notifier.subscribe("postgresql://local/test", "first") as wake:
        assert wake is None
        assert faulty.terminated
        assert notifier._conn is None
        assert notifier._subscribers == {}
        async with notifier.subscribe("postgresql://local/test", "second") as retry:
            assert retry is not None
            ready.add_listener.assert_awaited_once()
            _, notify = ready.add_listener.await_args.args
            notify(ready, 1, events.UI_EVENT_NOTIFY_CHANNEL, "second")
            assert retry.is_set()
    assert connect.await_count == 2
    ready.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_second_database_uses_polling_without_disrupting_active_listener(monkeypatch):
    ready = Connection()
    connect = AsyncMock(return_value=ready)
    install_connector(monkeypatch, connect)
    notifier = events._PGEventNotifier()
    async with (
        notifier.subscribe("postgresql://local/one", "first") as first,
        notifier.subscribe("postgresql://local/two", "second") as second,
    ):
        assert second is None and first is not None
        connect.assert_awaited_once()
        ready.close.assert_not_awaited()
    ready.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_last_close_releases_connection_and_preserves_sibling(monkeypatch):
    closing = asyncio.Event()

    async def pending_close():
        closing.set()
        await asyncio.Event().wait()

    ready = Connection(close=pending_close)
    install_connector(monkeypatch, AsyncMock(return_value=ready))
    notifier = events._PGEventNotifier()
    async def consumer():
        async with notifier.subscribe("postgresql://local/test", "first") as first:
            async with notifier.subscribe("postgresql://local/test", "second") as second:
                assert first is not None and second is not None
            assert notifier._total == 1

    last = asyncio.create_task(consumer())
    await asyncio.wait_for(closing.wait(), 1)
    last.cancel()
    with pytest.raises(asyncio.CancelledError):
        await last
    assert ready.terminated
    assert notifier._subscribers == {}
    assert notifier._conn is None and notifier._dsn is None


@pytest.mark.asyncio
async def test_listener_timeout_keeps_durable_polling_available(monkeypatch):
    async def stalled(*args):
        await asyncio.Event().wait()

    conn = Connection(add_listener=stalled)
    install_connector(monkeypatch, AsyncMock(return_value=conn))
    notifier = events._PGEventNotifier()
    monkeypatch.setattr(events, "_LISTEN_TIMEOUT_SECONDS", 0, raising=False)
    async with asyncio.timeout(1):
        async with notifier.subscribe("postgresql://local/test", "first") as wake:
            assert wake is None
    assert conn.terminated
    assert not notifier._subscribers


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_at", ["headers", "body", "header_cancel"])
async def test_http_stream_releases_slot_and_iterator_on_client_disconnect(monkeypatch, failure_at):
    from starlette.requests import ClientDisconnect

    from backend import api, database

    limit = events.StreamCapacity(maximum=1)
    entered = asyncio.Event()
    finalized = asyncio.Event()
    sending = asyncio.Event()
    async def frames(*args, **kwargs):
        entered.set()
        try:
            yield ": heartbeat\n\n"
        finally:
            finalized.set()

    monkeypatch.setattr(events, "STREAM_CAPACITY", limit)
    monkeypatch.setattr(api, "find_incident", AsyncMock(return_value=True))
    monkeypatch.setattr(events, "validate_event_cursor", AsyncMock())
    monkeypatch.setattr(events, "stream_incident_events", frames)
    monkeypatch.setattr(database, "get_session_maker", lambda: None)
    response = await api.stream_incident_updates(
        UUID(int=1), SimpleNamespace(is_disconnected=AsyncMock(return_value=False)),
        after_id=0, last_event_id=None, tenant_id="tenant", session=SimpleNamespace(rollback=AsyncMock()),
        principal=SimpleNamespace(subject="local", expires_at=None),
    )

    async def send(message):
        assert limit.active == 1
        if failure_at == "header_cancel":
            sending.set()
            await asyncio.Event().wait()
        if failure_at == "headers" or message["type"] == "http.response.body":
            raise OSError("client disconnected")

    task = asyncio.create_task(response(
        {"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), send,
    ))
    if failure_at == "header_cancel":
        await asyncio.wait_for(sending.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises((OSError, ClientDisconnect)):
            await task
    assert limit.active == 0
    assert entered.is_set() == (failure_at == "body")
    assert finalized.is_set() == entered.is_set()


@pytest.mark.asyncio
async def test_listener_mode_observable_without_endpoint_details_or_metrics_dependency(monkeypatch):
    from backend import telemetry

    captured = []
    class Counter:
        def add(self, amount, attributes):
            captured.append((amount, attributes))
    monkeypatch.setattr(telemetry, "_counter", lambda *unused: Counter())
    ready = Connection()
    connector = AsyncMock(side_effect=[TimeoutError("private-endpoint"), OSError("private-endpoint"), ready])
    install_connector(monkeypatch, connector)
    notifier = events._PGEventNotifier()
    for _ in range(2):
        async with notifier.subscribe("postgresql://local/test", "sensitive-key") as wake:
            assert wake is None
    async with notifier.subscribe("postgresql://local/test", "sensitive-key") as wake:
        assert wake is not None
        async with notifier.subscribe("postgresql://local/other", "sensitive-key") as second:
            assert second is None
    telemetry.record_stream_listener("do-not-log-this-value")
    assert captured == [(1, {"opsblaze.outcome": value}) for value in (
        "poll_timeout", "poll_unavailable", "listen", "poll_other_database", "other",
    )]
    def bad_meter(_mode):
        raise OSError("exporter offline")
    monkeypatch.setattr(events, "record_stream_listener", bad_meter)
    install_connector(monkeypatch, AsyncMock(return_value=Connection()))
    async with notifier.subscribe("postgresql://local/test", "sensitive-key") as wake:
        assert wake is not None
    assert notifier._total == 0 and notifier._conn is None


@pytest.mark.asyncio
async def test_after_termination_only_replacement_database_owns_its_wakes(monkeypatch):
    first, replacement = Connection(), Connection()
    install_connector(monkeypatch, AsyncMock(side_effect=[first, replacement]))
    notifier = events._PGEventNotifier()
    async with notifier.subscribe("postgresql://local/one", "incident") as old:
        first.on_terminate(first)
        assert old.is_set()
        old.clear()
        async with notifier.subscribe("postgresql://local/two", "incident") as current:
            _, notify = replacement.add_listener.await_args.args
            notify(replacement, 1, events.UI_EVENT_NOTIFY_CHANNEL, "incident")
            assert current.is_set() and not old.is_set()
        # An old polling stream must not keep the replacement database's socket open.
        replacement.close.assert_awaited_once()
    assert notifier._total == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["heartbeat", "gap", "notification"])
async def test_no_frame_after_expiry_during_pending_read(monkeypatch, result):
    from datetime import UTC, datetime

    now = 100
    monkeypatch.setattr(events, "time", SimpleNamespace(time=lambda: now))

    async def read(*args, **kw):
        nonlocal now
        if result != "notification":
            now = 101
        if result == "gap":
            raise events.ExpiredCursor(10)
        return [] if result == "heartbeat" else [
            SimpleNamespace(id=1, kind="ADMITTED", projection_version=1, created_at=datetime.now(UTC))
        ]

    async def admitted(*args):
        nonlocal now
        now = 101
        return False

    monkeypatch.setattr(events, "read_event_batch", read)
    monkeypatch.setattr(events, "is_stream_identity_revoked", admitted)
    async with aclosing(events.stream_incident_events(
        SimpleNamespace(kw={}), "tenant", UUID(int=1), 0, AsyncMock(return_value=False),
        poll_seconds=0, max_ticks=1, actor_id="test-actor", token_expires_at=101,
    )) as stream:
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
