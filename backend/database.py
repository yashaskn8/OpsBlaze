from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.postgres_transport import postgres_tls_options
from backend.settings import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    settings = get_settings()
    url = make_url(settings.database_url)
    options: dict = {"pool_pre_ping": True, "hide_parameters": True}
    tls = postgres_tls_options(url)
    if url.drivername == "postgresql+asyncpg":
        # Bound new connections and pool acquisition, not application transactions.
        options.update(pool_timeout=10, connect_args={"timeout": 10, **tls})
        if hasattr(settings, "db_pool_size"):
            options["pool_size"] = 20 if settings.db_pool_size is None else settings.db_pool_size
        if hasattr(settings, "db_max_overflow"):
            options["max_overflow"] = 20 if settings.db_max_overflow is None else settings.db_max_overflow
    return create_async_engine(url, **options)


@lru_cache
def get_session_maker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_session_maker()() as session:
        yield session


async def close_database() -> None:
    """Release the process pool on its owning loop, after clients have drained."""
    get_session_maker.cache_clear()
    if get_engine.cache_info().currsize:
        engine = get_engine()
        get_engine.cache_clear()
        await engine.dispose()


async def run_worker(main) -> None:
    try:
        await main()
    finally:
        await close_database()
