"""Dedicated source-bound PostgreSQL connection for monitoring workers."""

import os

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


from backend.postgres_transport import postgres_tls_options


def monitoring_engine():
    raw = os.environ.get("OPSBLAZE_MONITORING_DATABASE_URL")
    if not raw:
        raise ValueError("dedicated monitoring database URL required")
    url = make_url(raw)
    if url.drivername != "postgresql+asyncpg" or not url.username:
        raise ValueError("dedicated PostgreSQL login required")
    return create_async_engine(url, pool_pre_ping=True, hide_parameters=True,
                               pool_timeout=10, pool_size=2, max_overflow=0,
                               connect_args={"timeout": 10, "server_settings": {"statement_timeout": "10000"},
                                             **postgres_tls_options(url)})


async def verify_ingest_role(engine, request):
    """Reject privileged or shared logins before any telemetry collection."""
    from backend.monitoring_store import check_source

    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        allowed = await session.scalar(text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles r WHERE r.rolname = session_user
                  AND current_user = session_user AND r.rolcanlogin
                  AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication)
                  AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid)
                  AND NOT pg_catalog.has_schema_privilege(session_user, 'public', 'CREATE')
                  AND NOT EXISTS (
                      SELECT 1 FROM pg_catalog.pg_class c
                      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                      WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f','S')
                        AND (c.relowner = r.oid OR CASE WHEN c.relkind = 'S'
                          THEN pg_catalog.has_sequence_privilege(c.oid, 'USAGE,SELECT,UPDATE')
                          ELSE (
                            pg_catalog.has_table_privilege(c.oid, 'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                            OR pg_catalog.has_any_column_privilege(c.oid, 'UPDATE,REFERENCES')
                            OR (c.relname NOT IN ('monitoring_source','monitoring_observation','monitoring_run')
                                AND (pg_catalog.has_table_privilege(c.oid, 'SELECT,INSERT')
                                     OR pg_catalog.has_any_column_privilege(c.oid, 'SELECT,INSERT')))
                            OR (c.relname = 'monitoring_source'
                                AND (pg_catalog.has_table_privilege(c.oid, 'INSERT')
                                     OR pg_catalog.has_any_column_privilege(c.oid, 'INSERT')))
                          ) END)
                  )
            )
        """))
        if allowed is not True:
            raise ValueError("monitoring database login is not restricted")
        await check_source(session, request["tenant"], request["source"], request["config_sha256"])
