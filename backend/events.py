"""P1 tenant-scoped SSE notifications with bounded replay.

Notification data is advisory: clients must refetch the versioned snapshot.
Each tick owns a fresh database session; streaming never holds a transaction.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from threading import Lock
from uuid import UUID
from weakref import WeakKeyDictionary

from sqlalchemy import and_, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import JSONResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from backend.models import RevokedIdentity, UIEvent, UIEventWatermark
from backend.postgres_transport import postgres_tls_options
from backend.telemetry import record_stream_listener


class StreamCapacity:
    """Per-process stream cap; a durable cursor survives rejected reconnects."""

    def __init__(self, maximum: int = 32):
        if maximum < 1:
            raise ValueError("stream limit must be positive")
        self.maximum = maximum
        self.active = 0
        self._lock = Lock()

    def claim(self) -> bool:
        with self._lock:
            if self.active >= self.maximum:
                return False
            self.active += 1
            return True

    def release(self) -> None:
        with self._lock:
            if self.active < 1:
                raise RuntimeError("stream capacity over-released")
            self.active -= 1


STREAM_CAPACITY = StreamCapacity()


class IncidentStreamResponse(StreamingResponse):
    """Own a slot only while ASGI is actually sending this response."""

    def __init__(self, events: AsyncGenerator[str, None], capacity: StreamCapacity):
        self._events = events
        self._capacity = capacity
        super().__init__(
            events, media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._capacity.claim():
            await JSONResponse(
                {"detail": "incident event stream capacity exhausted"}, status_code=503,
                headers={"Retry-After": "3"},
            )(scope, receive, send)
            return
        try:
            # A disconnect may precede the very first iterator step, or may
            # interrupt a body send while the iterator is paused at a yield.
            async with aclosing(self._events):
                await super().__call__(scope, receive, send)
        finally:
            self._capacity.release()


_LOG = logging.getLogger(__name__)
UI_EVENT_NOTIFY_CHANNEL = "opsblaze_ui_events"
# LISTEN is only a latency optimization; a delayed setup must not stall snapshot polling.
_LISTEN_TIMEOUT_SECONDS = 2.0


def _asyncpg_dsn(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + url[len("postgresql+asyncpg://") :]
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


async def notify_ui_event(
    session: AsyncSession,
    tenant_id: str,
    incident_id: UUID,
) -> None:
    """Emit transactional PostgreSQL NOTIFY after commit; no-op on SQLite."""
    try:
        bind = session.get_bind()
    except (AttributeError, RuntimeError, SQLAlchemyError):
        return
    if bind is None or bind.dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": UI_EVENT_NOTIFY_CHANNEL, "payload": f"{tenant_id}:{incident_id}"},
    )


class _PGEventNotifier:
    """Single shared asyncpg LISTEN connection per asyncio event loop."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._conn = None
        self._dsn: str | None = None
        self._subscribers: dict[tuple[str, str], set[asyncio.Event]] = {}

    @property
    def _total(self) -> int:
        return sum(map(len, self._subscribers.values()))

    def _on_notify(self, conn, _pid: int, _channel: str, payload: str) -> None:
        if self._conn is conn and self._dsn is not None:
            for wake in self._subscribers.get((self._dsn, payload), ()):
                wake.set()

    def _on_terminate(self, conn) -> None:
        if self._conn is not conn:
            return
        dsn = self._dsn
        self._conn = self._dsn = None
        for (subscriber_dsn, _), bucket in self._subscribers.items():
            if subscriber_dsn == dsn:
                for wake in bucket:
                    wake.set()

    async def _register(self, dsn: str, key: str, wake: asyncio.Event) -> bool:
        import asyncpg

        async with asyncio.timeout(_LISTEN_TIMEOUT_SECONDS), self._lock:
            if self._conn is not None and not self._conn.is_closed():
                if self._dsn != dsn:
                    # Do not evict a live listener for another database. Its
                    # notifications are advisory; this stream falls back to polling.
                    return False
            else:
                self._conn = self._dsn = None
                tls = postgres_tls_options(make_url(dsn))
                conn = await asyncpg.connect(_asyncpg_dsn(dsn), **tls)
                # Keep the connection private until LISTEN is actually installed.
                # Cancellation at any await before publication releases ownership.
                try:
                    await conn.add_listener(UI_EVENT_NOTIFY_CHANNEL, self._on_notify)
                    conn.add_termination_listener(self._on_terminate)
                    if conn.is_closed():
                        raise ConnectionError("notification connection closed during setup")
                    self._conn, self._dsn = conn, dsn
                finally:
                    if self._conn is not conn:
                        conn.terminate()
            self._subscribers.setdefault((dsn, key), set()).add(wake)
            return True

    @asynccontextmanager
    async def subscribe(self, dsn: str, key: str) -> AsyncIterator[asyncio.Event | None]:
        wake = asyncio.Event()
        try:
            registered = await self._register(dsn, key, wake)
            mode = "listen" if registered else "poll_other_database"
        except TimeoutError:
            registered, mode = False, "poll_timeout"
        except Exception:
            # A missed wake cannot lose an event: the stream always polls the
            # durable tenant-scoped event page. Task cancellation must propagate.
            registered, mode = False, "poll_unavailable"
        try:
            try:
                record_stream_listener(mode)
            except Exception:
                # The optional metrics transport must not break either delivery path.
                # Fixed text, no exception details or credentials enter logs.
                _LOG.debug("Stream listener metric unavailable")
            yield wake if registered else None
        finally:
            if registered:
                # No await before detaching. Cancellation cannot leave a phantom
                # subscriber, and another stream may open while the old link closes.
                bucket = self._subscribers[dsn, key]
                bucket.remove(wake)
                if not bucket:
                    del self._subscribers[dsn, key]
                # Subscribers from a lost connection may still be polling.
                # They do not own the replacement database's LISTEN connection.
                if self._dsn == dsn and self._conn is not None and not any(
                    owner == dsn for owner, _ in self._subscribers
                ):
                    conn = self._conn
                    self._conn = self._dsn = None
                    try:
                        async with asyncio.timeout(_LISTEN_TIMEOUT_SECONDS):
                            await conn.close()
                    except asyncio.CancelledError:
                        conn.terminate()
                        raise
                    except Exception:
                        conn.terminate()


_LOOP_NOTIFIERS: WeakKeyDictionary[asyncio.AbstractEventLoop, _PGEventNotifier] = WeakKeyDictionary()


def _loop_notifier() -> _PGEventNotifier:
    loop = asyncio.get_running_loop()
    notifier = _LOOP_NOTIFIERS.get(loop)
    if notifier is None:
        notifier = _PGEventNotifier()
        _LOOP_NOTIFIERS[loop] = notifier
    return notifier


class StreamAccessRevoked(Exception):
    """Stop an established stream when its bearer identity is revoked."""


class ExpiredCursor(Exception):
    def __init__(self, min_after_id: int) -> None:
        self.min_after_id = min_after_id
        super().__init__("notification cursor requires snapshot resync")


async def validate_event_cursor(
    session: AsyncSession, tenant_id: str, incident_id: UUID, after_id: int,
) -> None:
    watermark = await session.get(
        UIEventWatermark, (tenant_id, incident_id)
    )
    if watermark is not None and after_id < watermark.last_purged_id:
        raise ExpiredCursor(watermark.last_purged_id)


async def read_event_batch(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    incident_id: UUID,
    after_id: int,
    *,
    actor_id: str | None = None,
) -> list[UIEvent]:
    async with sessions() as session:
        if actor_id is not None and await session.get(
            RevokedIdentity, (tenant_id, actor_id)
        ) is not None:
            raise StreamAccessRevoked()
        return await read_event_page(session, tenant_id, incident_id, after_id)


async def read_event_page(
    session: AsyncSession, tenant_id: str, incident_id: UUID, after_id: int,
) -> list[UIEvent]:
    """Read notifications and the retention watermark in one snapshot."""
    watermark = select(UIEventWatermark.last_purged_id).where(
        UIEventWatermark.tenant_id == tenant_id,
        UIEventWatermark.incident_id == incident_id,
    ).scalar_subquery()
    floor = select(func.coalesce(watermark, 0).label("minimum")).subquery()
    # The left join retains the watermark when no notification is available.
    rows = (await session.execute(
        select(floor.c.minimum, UIEvent)
        .select_from(floor)
        .outerjoin(
            UIEvent,
            and_(
                UIEvent.tenant_id == tenant_id,
                UIEvent.incident_id == incident_id,
                UIEvent.id > after_id,
                floor.c.minimum <= after_id,
            ),
        )
        .order_by(UIEvent.id)
        .limit(100)
    )).all()
    minimum = rows[0][0]
    if after_id < minimum:
        raise ExpiredCursor(minimum)
    return [item for _, item in rows if item is not None]


async def is_stream_identity_revoked(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str, actor_id: str,
) -> bool:
    # A batch can hold 100 prefetched events. Recheck between frames, not
    # just before the batch, so revocations do not leak its remaining rows.
    async with sessions() as session:
        return await session.get(
            RevokedIdentity, (tenant_id, actor_id),
        ) is not None


def encode_sse(event: UIEvent) -> str:
    body = json.dumps(
        {
            "id": event.id,
            "kind": event.kind,
            "projection_version": event.projection_version,
            "created_at": event.created_at.isoformat(),
        },
        separators=(",", ":"),
    )
    return f"id: {event.id}\nevent: incident\ndata: {body}\n\n"


async def _wait_for_wake(wake_event: asyncio.Event | None, poll_seconds: float) -> None:
    if wake_event is None or poll_seconds <= 0:
        await asyncio.sleep(poll_seconds)
        return
    try:
        await asyncio.wait_for(wake_event.wait(), timeout=poll_seconds)
    except TimeoutError:
        pass


async def stream_incident_events(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    incident_id: UUID,
    after_id: int,
    disconnected: Callable[[], Awaitable[bool]],
    poll_seconds: float = 2.0,
    max_ticks: int = 30,
    actor_id: str | None = None,
    token_expires_at: int | None = None,
) -> AsyncGenerator[str, None]:
    """Bound each stream lifetime so a reconnect can recover missed events."""
    bind = sessions.kw.get("bind")
    pg_dsn: str | None = None
    if poll_seconds > 0 and bind is not None and bind.dialect.name == "postgresql":
        pg_dsn = bind.url.render_as_string(hide_password=False)

    @asynccontextmanager
    async def _maybe_listen() -> AsyncIterator[asyncio.Event | None]:
        if pg_dsn is None:
            yield None
        else:
            async with _loop_notifier().subscribe(pg_dsn, f"{tenant_id}:{incident_id}") as ev:
                yield ev

    def expired() -> bool:
        return token_expires_at is not None and time.time() >= token_expires_at

    async with _maybe_listen() as wake_event:
        ticks_remaining = max_ticks
        while ticks_remaining > 0:
            ticks_remaining -= 1
            if expired():
                return
            if await disconnected():
                return
            if wake_event is not None:
                wake_event.clear()
            try:
                rows = await read_event_batch(
                    sessions, tenant_id, incident_id, after_id, actor_id=actor_id,
                )
            except StreamAccessRevoked:
                return
            except ExpiredCursor as gap:
                if expired():
                    return
                yield (
                    "event: gap\n"
                    + "data: " + json.dumps(
                        {"min_after_id": gap.min_after_id}
                    ) + "\n\n"
                )
                return
            if rows:
                for event in rows:
                    if expired():
                        return
                    if actor_id is not None:
                        try:
                            if await is_stream_identity_revoked(
                                sessions, tenant_id, actor_id,
                            ):
                                return
                        except Exception:
                            # Failure of the deny-list must close, not fail open.
                            return
                    if await disconnected() or expired():
                        return
                    after_id = event.id
                    yield encode_sse(event)
                if wake_event is not None:
                    continue
            else:
                if expired():
                    return
                yield ": heartbeat\n\n"
            await _wait_for_wake(wake_event, poll_seconds)
