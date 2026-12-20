"""Create a private ephemeral native cluster and qualify tenant-bound ingestion."""

import asyncio
import os
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_analytics import analyze
from backend.security_ingest import DOMAIN, SecurityEvent, canonical, ingest, read_events


async def exercise(host):
    async def connect(user):
        return await asyncpg.connect(host=host, user=user, database="postgres", timeout=5)

    owner = await connect("lab")
    await owner.execute(Path("scripts/security_ingest.sql").read_text())
    await owner.execute("""
        CREATE ROLE exporter LOGIN;
        CREATE ROLE analyst LOGIN;
        CREATE ROLE unrelated LOGIN;
        GRANT USAGE ON SCHEMA titan_ingest TO exporter,analyst,unrelated;
        GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter,analyst,unrelated;
        GRANT INSERT ON titan_ingest.event,titan_ingest.batch TO exporter;
    """)
    key = Ed25519PrivateKey.generate()
    await owner.execute("""INSERT INTO titan_ingest.source VALUES
        ('a','fw','firewall','exporter','analyst',ARRAY['asset'],$1,true)""",
                        key.public_key().public_bytes_raw())
    now = datetime.fromtimestamp(int(datetime.now(UTC).timestamp()) // 300 * 300 - 1, UTC)
    writer, retry, reader, outsider = await asyncio.gather(
        connect("exporter"), connect("exporter"), connect("analyst"), connect("unrelated"))

    def line(i, action="deny"):
        payload = canonical(SecurityEvent(version=1, event_id=str(i), tenant="a", source="fw", asset="asset",
                                          observed=now, action=action, outcome="unknown", kind="firewall"))
        return key.sign(DOMAIN + payload).hex().encode() + b" " + payload

    try:
        raw = b"\n".join(line(i) for i in range(500))
        start = time.perf_counter()
        counts = await asyncio.gather(ingest(writer, "a", "fw", raw), ingest(retry, "a", "fw", raw))
        elapsed = time.perf_counter() - start
        assert sorted(counts) == [0, 500]
        try:
            await ingest(writer, "a", "fw", line(501) + b"\n" + line(1, "allow"))
        except ValueError as exc:
            assert "conflicting" in str(exc)
        else:
            raise AssertionError("conflicting replay admitted")
        assert await outsider.fetchval("SELECT count(*) FROM titan_ingest.event") == 0
        assert await owner.fetchval("SELECT count(*) FROM titan_ingest.batch") == 1
        window = (reader, "a", now - timedelta(seconds=1), now + timedelta(seconds=1))
        verified = await read_events(*window)
        assert len(verified) == 500
        result = analyze(verified, "a", now + timedelta(seconds=1))
        assert result["reports"][0]["current"]["denials"] == 500
        assert not result["promotion_eligible"]
        assert await ingest(writer, "a", "fw", line(1)) == 0
        assert await owner.fetchval("SELECT count(*) FROM titan_ingest.batch") == 1
        try:
            await read_events(*window, limit=499)
        except OverflowError:
            pass
        else:
            raise AssertionError("silent truncation")
        load_start = time.perf_counter()
        for batch in range(1, 21):
            unique = b"\n".join(line(i) for i in range(batch*500, (batch+1)*500))
            assert await ingest(writer, "a", "fw", unique) == 500
        duration = time.perf_counter() - load_start
        assert await owner.fetchval("SELECT count(*) FROM titan_ingest.event") == 10500
        print(f"20 serial batches including signing, {10000 / duration:.1f} rows/s over {duration:.2f}s")
        await owner.execute("UPDATE titan_ingest.source SET enabled=false")
        assert await reader.fetchval("SELECT count(*) FROM titan_ingest.event") == 0
        print(f"500 unique records, 500 concurrent retries, {elapsed:.3f}s. Isolation, rollback and revocation passed.")
    finally:
        for conn in (writer, retry, reader, outsider, owner):
            await conn.close(timeout=3)


def main():
    if not __debug__:
        raise RuntimeError("qualification requires assertions")
    with tempfile.TemporaryDirectory(dir="/tmp" if os.name == "posix" else None) as host:
        db = str(Path(host) / "pg")
        subprocess.run(["initdb", "-D", db, "-U", "lab", "-A", "trust", "--auth-host=reject",
                        "--locale=C", "-E", "UTF8"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["pg_ctl", "-D", db, "-l", str(Path(host) / "log"),
                        "-o", f"-k {host} -h ''", "start"], check=True)
        try:
            asyncio.run(exercise(host))
        finally:
            subprocess.run(["pg_ctl", "-D", db, "-m", "fast", "stop"], check=True)


if __name__ == "__main__":
    main()
