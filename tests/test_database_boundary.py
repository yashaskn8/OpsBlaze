from types import SimpleNamespace

import pytest

from backend import database


@pytest.fixture(autouse=True)
async def isolate_database_boundary_caches():
    # Other in-process HTTP tests can legitimately initialize a process-local
    # sessionmaker without ever opening a connection. Drain both caches before
    # installing the test's DSN, and never leak this module's factory onward.
    await database.close_database()
    try:
        yield
    finally:
        await database.close_database()


@pytest.mark.parametrize('dsn,expected', [
    ('postgresql+asyncpg://fixture:fixture@localhost/test', {'pool_timeout': 10, 'connect_args': {'timeout': 10}}),
    ('sqlite+aiosqlite:///:memory:', {}),
])
def test_engine_options_and_cached_initialization(monkeypatch, dsn, expected):
    calls = []
    engine = object()
    monkeypatch.setattr(database, 'get_settings', lambda: SimpleNamespace(database_url=dsn))

    def create(url, **options):
        calls.append((url.drivername, options))
        return engine

    monkeypatch.setattr(database, 'create_async_engine', create)
    database.get_engine.cache_clear()
    try:
        assert database.get_engine() is engine
        assert database.get_engine() is engine
        assert calls == [(dsn.split(':', 1)[0], {'pool_pre_ping': True, 'hide_parameters': True, **expected})]
    finally:
        database.get_engine.cache_clear()


async def test_worker_failure_drains_pool_and_invalidates_factory(monkeypatch):
    from sqlalchemy import text
    monkeypatch.setattr(database, 'get_settings', lambda: SimpleNamespace(database_url='sqlite+aiosqlite:///:memory:'))
    pools = []

    async def failing():
        factory = database.get_session_maker()
        pools.append(factory.kw["bind"].pool)
        async with factory() as session:
            await session.execute(text("select 1"))
        raise RuntimeError("worker failed")

    for _ in range(2):
        with pytest.raises(RuntimeError, match="worker failed"):
            await database.run_worker(failing)
        assert not database.get_session_maker.cache_info().currsize
        assert not database.get_engine.cache_info().currsize
    assert pools[0] is not pools[1]
