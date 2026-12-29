import os
import secrets
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.models import Base
from backend.settings import get_settings


@pytest.fixture
def readable_proc(monkeypatch, tmp_path):
    """Use live Linux counters on Linux. On Windows require native missingness
    before exercising the real parser on an explicit Linux fixture.
    """
    if os.name != "nt":
        return
    from backend import live_collector as collector

    state = collector.CollectorState()
    metrics, network, snapshot = collector.collect_host_and_network_observations(
        tenant="t-local", metric_source="host", net_source="net", state=state,
    )
    assert metrics == network == []
    assert snapshot["proc"]["cpu_ratio"] is snapshot["proc"]["memory_ratio"] is None
    assert snapshot["tcp"] == {"established": None, "listen": None}
    assert state.last_success_by_source == {}
    assert state.consecutive_failures == {"host": 1, "net": 1}

    proc = tmp_path / "fixture-proc"
    (proc / "42").mkdir(parents=True)
    (proc / "42" / "statm").write_text("100 20\n")
    (proc / "meminfo").write_text("MemTotal: 800 kB\n")
    (proc / "net").mkdir()
    (proc / "net" / "tcp").write_text("sl local_address rem_address st\n0: 0100007F:1538 00000000:0000 0A\n")

    def path(value):
        return proc / value[6:] if isinstance(value, str) and value.startswith("/proc/") else Path(value)

    monkeypatch.setattr(collector, "Path", path)
    monkeypatch.setattr(collector, "os", SimpleNamespace(
        name="posix", getpid=lambda: 42, getloadavg=lambda: (1., 1., 1.), cpu_count=lambda: 4,
        sysconf=lambda key: 4096, replace=os.replace, open=os.open, fstat=os.fstat,
    ))


@pytest.fixture
async def sessions_fixture() -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def native_sessions_fixture() -> AsyncIterator[async_sessionmaker]:
    database_url = get_settings().database_url
    assert database_url.startswith("postgresql+asyncpg:")
    engine = create_async_engine(database_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def isolate_worker_pool(request):
    if request.node.get_closest_marker("integration") and (cli := os.getenv("OPSBLAZE_TEST_TEMPORAL_CLI")):
        from temporalio.testing import WorkflowEnvironment

        request.getfixturevalue("monkeypatch").setattr(
            WorkflowEnvironment, "start_local",
            partial(WorkflowEnvironment.start_local, dev_server_existing_path=cli),
        )
    if request.node.get_closest_marker("pg_e2e"):
        if os.getenv("OPSBLAZE_TEST_ISOLATED_PG") == "1":
            request.getfixturevalue("fresh_pg_database")
        request.getfixturevalue("worker_database_lifetime")


@pytest.fixture(scope="session")
def pg_template():
    from tests.native_cluster import migrated_cluster

    with migrated_cluster() as env:
        yield env


@pytest.fixture
def fresh_pg_database(pg_template, monkeypatch):
    from tests.native_cluster import isolated_database

    with isolated_database(pg_template) as urls:
        for key, value in urls.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv("OPSBLAZE_LOCAL_TOKEN", secrets.token_hex(24))
        monkeypatch.setenv("OPSBLAZE_REVIEW_TOKEN", secrets.token_hex(24))
        get_settings.cache_clear()
        try:
            yield
        finally:
            get_settings.cache_clear()


@pytest.fixture
async def worker_database_lifetime():
    # Native activities can open the process pool alongside the test's own engine.
    from backend.database import close_database

    try:
        yield
    finally:
        await close_database()
