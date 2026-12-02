import os

import pytest
from pydantic import ValidationError

from backend.settings import Settings, get_settings


def test_repr_does_not_include_credentials():
    settings = Settings(_env_file=None, database_url='fixture-dsn', projector_database_url='projector-dsn',
                        local_token='operator-fixture', review_token='review-fixture', temporal_api_key='temporal-fixture')
    for rendered in (repr(settings), str(settings)):
        for value in ('fixture-dsn', 'projector-dsn', 'operator-fixture', 'review-fixture', 'temporal-fixture'):
            assert value not in rendered
    assert settings.local_token == 'operator-fixture'


@pytest.mark.parametrize('value', ['not ascii\u00e9', 'white space', 'line\nbreak', '\x7f'])
def test_invalid_local_credentials_rejected(value):
    with pytest.raises(ValidationError, match='printable non-whitespace ASCII'):
        Settings(_env_file=None, local_token=value)


def test_credentials_file_requires_private_regular_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('OPSBLAZE_LOCAL_TOKEN', raising=False)
    path = tmp_path / 'credentials.env'
    path.write_text('OPSBLAZE_LOCAL_TOKEN=operator-fixture\n')
    path.chmod(0o600)
    monkeypatch.setenv('OPSBLAZE_CREDENTIALS_FILE', str(path))
    get_settings.cache_clear()
    try:
        assert get_settings().local_token == 'operator-fixture'
        get_settings.cache_clear()
        if os.name == 'posix':
            path.chmod(0o644)
            with pytest.raises(ValueError, match='private'):
                get_settings()
            path.chmod(0o600)
            alias = tmp_path / 'alias.env'
            alias.symlink_to(path)
            monkeypatch.setenv('OPSBLAZE_CREDENTIALS_FILE', str(alias))
            with pytest.raises(ValueError, match='regular'):
                get_settings()
            alias.unlink()
        alias = tmp_path / 'hardlink.env'
        os.link(path, alias)
        monkeypatch.setenv('OPSBLAZE_CREDENTIALS_FILE', str(path))
        with pytest.raises(ValueError, match='one link'):
            get_settings()
    finally:
        get_settings.cache_clear()


def test_local_credential_length_matches_request_boundary():
    assert len(Settings(_env_file=None, local_token='a' * 8192).local_token) == 8192
    with pytest.raises(ValidationError, match='printable non-whitespace ASCII'):
        Settings(_env_file=None, local_token='a' * 8193)


@pytest.mark.parametrize('field,value', [
    ('worker_heartbeat_seconds', 0), ('worker_heartbeat_seconds', -1),
    ('worker_heartbeat_seconds', 3601), ('worker_stale_seconds', 0),
    ('worker_stale_seconds', -1), ('worker_stale_seconds', 86401),
    ('db_pool_size', 4), ('db_pool_size', 101),
    ('db_max_overflow', -1), ('db_max_overflow', 101),
])
def test_worker_timing_configuration_is_bounded(field, value):
    with pytest.raises(ValidationError, match=field):
        Settings(_env_file=None, **{field: value})


def test_postgres_pool_options_forward_when_configured(monkeypatch):
    from backend import database

    calls = []
    monkeypatch.setattr(
        database, "get_settings",
        lambda: Settings(
            _env_file=None,
            database_url="postgresql+asyncpg://fixture:fixture@localhost/test",
            db_pool_size=20, db_max_overflow=15,
        ),
    )
    monkeypatch.setattr(database, "create_async_engine", lambda url, **opts: calls.append(opts) or object())
    database.get_engine.cache_clear()
    try:
        database.get_engine()
        assert calls == [{
            "pool_pre_ping": True, "hide_parameters": True,
            "pool_timeout": 10, "connect_args": {"timeout": 10},
            "pool_size": 20, "max_overflow": 15,
        }]
    finally:
        database.get_engine.cache_clear()
