from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.settings import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    settings = get_settings()
    url = make_url(settings.database_url)
    options: dict = {"pool_pre_ping": True, "hide_parameters": True}
    if url.drivername == "postgresql+asyncpg":
        # Bound new connections and pool acquisition, not application transactions.
        options.update(pool_timeout=10, connect_args={"timeout": 10})
        if (pool_size := getattr(settings, "db_pool_size", None)) is not None:
            options["pool_size"] = pool_size
        if (max_overflow := getattr(settings, "db_max_overflow", None)) is not None:
            options["max_overflow"] = max_overflow
    return create_async_engine(url, **options)


@lru_cache
def get_session_maker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_session_maker()() as session:
        yield session
