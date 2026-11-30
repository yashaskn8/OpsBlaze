from types import SimpleNamespace

import pytest

from backend import database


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
