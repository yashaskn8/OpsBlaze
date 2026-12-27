"""Live PostgreSQL commit/rollback, wake isolation, and listener shutdown."""
import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text

from backend.events import UI_EVENT_NOTIFY_CHANNEL, _PGEventNotifier

pytestmark = [pytest.mark.integration, pytest.mark.pg_e2e, pytest.mark.asyncio]


async def test_shared_postgres_listener_wakes_only_committed_matching_key(native_sessions_fixture):
    bind = native_sessions_fixture.kw["bind"]
    dsn = bind.url.render_as_string(hide_password=False)
    notifier = _PGEventNotifier()
    matching, other = f"test:{uuid4()}", f"test:{uuid4()}"
    notify = text("SELECT pg_notify(:channel, :payload)")
    async with notifier.subscribe(dsn, matching) as first, notifier.subscribe(dsn, other) as second:
        assert first is not None and second is not None
        connection = notifier._conn
        assert connection is not None and not connection.is_closed()
        async with native_sessions_fixture() as session:
            await session.execute(notify, {"channel": UI_EVENT_NOTIFY_CHANNEL, "payload": other})
            await session.rollback()
            await session.execute(notify, {"channel": UI_EVENT_NOTIFY_CHANNEL, "payload": matching})
            await session.commit()
        await asyncio.wait_for(first.wait(), 5)
        assert not second.is_set()
        assert notifier._total == 2
    assert connection.is_closed()
    assert notifier._total == 0
    assert notifier._conn is None
