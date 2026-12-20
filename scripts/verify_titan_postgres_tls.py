"""Verify installed TITAN PostgreSQL clients against one disposable loopback server."""

import argparse
import asyncio
import json
import os
import ssl
from pathlib import Path

import asyncpg
from sqlalchemy import text
from sqlalchemy.engine import make_url

from backend.database import get_engine
from backend.events import _PGEventNotifier
from backend.monitoring_database import monitoring_engine
from backend.settings import get_settings

_OWNER = "postgresql+asyncpg://titan_native_owner:ci-only-owner@localhost:5432/opsblaze_titan_disposable"
_INGEST = "postgresql+asyncpg://titan_native_ingest:ci-only-ingest@localhost:5432/opsblaze_titan_disposable"
_ENCRYPTED = "SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()"


async def expect_failure(connect, exception, detail):
    try:
        await connect()
    except exception as exc:
        if not detail(exc):
            raise RuntimeError("unexpected rejection reason") from exc
    else:
        raise RuntimeError("TLS connection should have been rejected")


async def qualify(other_ca: Path, plain: bool):
    if (os.environ.get("TITAN_DISPOSABLE_NATIVE_E2E") != "1"
            or get_settings().environment != "development"
            or get_settings().database_url != _OWNER
            or os.environ.get("OPSBLAZE_MONITORING_DATABASE_URL") != _INGEST
            or os.environ.get("OPSBLAZE_TITAN_POSTGRES_TLS") != "verify-full"):
        raise ValueError("dedicated disposable loopback PostgreSQL fixture required")
    owner = get_engine()

    async def check(engine):
        async with engine.connect() as conn:
            return await conn.scalar(text(_ENCRYPTED))

    if plain:
        control = await asyncpg.connect(**make_url(_OWNER).translate_connect_args(username="user"), ssl=False, timeout=10)
        try:
            if await control.fetchval(_ENCRYPTED) is not False:
                raise RuntimeError("plaintext control is not connected to the no-TLS fixture")
        finally:
            await control.close()
        try:
            await expect_failure(lambda: check(owner), ConnectionError, lambda exc: "rejected SSL upgrade" in str(exc))
        finally:
            await owner.dispose()
        print(json.dumps({"plain_control_connected": True, "plaintext_fallback_rejected": True}))
        return

    ingest = monitoring_engine()
    try:
        if not await check(owner) or not await check(ingest):
            raise RuntimeError("both login paths must be encrypted")
        notifier = _PGEventNotifier()
        async with notifier.subscribe(_OWNER, "fixture:1") as wake:
            if wake is None or await notifier._conn.fetchval(_ENCRYPTED) is not True:
                raise RuntimeError("event LISTEN must be encrypted")

        async def check_ingest(dsn):
            os.environ["OPSBLAZE_MONITORING_DATABASE_URL"] = dsn
            engine = monitoring_engine()
            try:
                return await check(engine)
            finally:
                await engine.dispose()

        await expect_failure(lambda: check_ingest(_INGEST.replace("@localhost:", "@127.0.0.1:")),
                             ssl.SSLCertVerificationError, lambda exc: "IP address mismatch" in exc.verify_message)
        rejected = _PGEventNotifier()
        async with rejected.subscribe(_OWNER.replace("@localhost:", "@127.0.0.1:"), "fixture:2") as wake:
            if wake is not None or rejected._conn is not None:
                raise RuntimeError("event LISTEN accepted a mismatched identity")
        os.environ["OPSBLAZE_TITAN_POSTGRES_CA_FILE"] = str(other_ca)
        await expect_failure(lambda: check_ingest(_INGEST), ssl.SSLCertVerificationError,
                             lambda exc: "issuer certificate" in exc.verify_message)
    finally:
        await ingest.dispose()
        await owner.dispose()
    print(json.dumps({"api_encrypted": True, "ingest_encrypted": True, "listen_encrypted": True,
                      "wrong_san_rejected": True, "listen_wrong_san_rejected": True, "wrong_ca_rejected": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("other_ca", type=Path)
    parser.add_argument("--plain", action="store_true")
    args = parser.parse_args()
    asyncio.run(qualify(args.other_ca, args.plain))
