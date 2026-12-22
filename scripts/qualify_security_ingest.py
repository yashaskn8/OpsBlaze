"""Create a private ephemeral native cluster and qualify tenant-bound ingestion."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_analytics import analyze
from backend.security_ingest import (
    DOMAIN,
    DOMAIN_V2,
    BackpressureError,
    IngestMetrics,
    SecurityEvent,
    SecurityEventV2,
    canonical,
    commit_checkpoint,
    enforce_retention,
    ingest,
    ingest_with_receipt,
    read_events,
    read_events_from_checkpoint,
    read_late_events,
    source_health_summary,
)

PG_WIN_BIN = Path(".venv/opsblaze-native/postgresql16/pgsql/bin")


def _pg_bin(name: str) -> str:
    if os.name == "nt":
        cand = PG_WIN_BIN / f"{name}.exe"
        if cand.is_file():
            return str(cand)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"PostgreSQL binary not found: {name}")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def exercise(host: str, port: int | None = None) -> dict:
    async def connect(user: str):
        kwargs = dict(host=host, user=user, database="postgres", timeout=5)
        if port is not None:
            kwargs["port"] = port
        return await asyncpg.connect(**kwargs)

    owner = await connect("lab")
    await owner.execute(Path("scripts/security_ingest.sql").read_text(encoding="utf-8"))
    await owner.execute("""
        CREATE ROLE exporter LOGIN NOINHERIT;
        CREATE ROLE analyst LOGIN NOINHERIT;
        CREATE ROLE unrelated LOGIN NOINHERIT;
        GRANT USAGE ON SCHEMA titan_ingest TO exporter,analyst,unrelated;
        GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter,analyst,unrelated;
        GRANT INSERT ON titan_ingest.event,titan_ingest.batch,titan_ingest.source_health TO exporter;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA titan_ingest TO exporter;
        GRANT UPDATE ON titan_ingest.source_health TO exporter;
        GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO analyst;
    """)
    key = Ed25519PrivateKey.generate()
    key_k8s = Ed25519PrivateKey.generate()
    await owner.execute("""INSERT INTO titan_ingest.source VALUES
        ('a','fw','firewall','exporter','analyst',ARRAY['asset','asset-held'],$1,true)""",
                        key.public_key().public_bytes_raw())
    await owner.execute("""INSERT INTO titan_ingest.source VALUES
        ('a','k8s','kubernetes','exporter','analyst',ARRAY['asset'],$1,true)""",
                        key_k8s.public_key().public_bytes_raw())
    await owner.execute("""INSERT INTO titan_ingest.asset(tenant,asset,criticality,tier,owner) VALUES
        ('a','asset','high','edge','secops'), ('a','asset-held','critical','core','secops')""")
    now = datetime.fromtimestamp(int(datetime.now(UTC).timestamp()) // 300 * 300 - 1, UTC)
    writer, retry, reader, outsider = await asyncio.gather(
        connect("exporter"), connect("exporter"), connect("analyst"), connect("unrelated"))

    def line(i, action="deny", asset="asset", obs=None):
        payload = canonical(SecurityEvent(version=1, event_id=str(i), tenant="a", source="fw", asset=asset,
                                          observed=obs or now, action=action, outcome="unknown", kind="firewall"))
        return key.sign(DOMAIN + payload).hex().encode() + b" " + payload

    def line_v2(i, obs=None):
        payload = canonical(SecurityEventV2(
            version=2, event_id=f"k8s-{i}", tenant="a", source="k8s", asset="asset",
            observed=obs or now, action="rbac_change", outcome="failure", kind="kubernetes",
            cluster="prod-1", namespace="kube-system", change_id="chg-9", severity=8,
        ))
        return key_k8s.sign(DOMAIN_V2 + payload).hex().encode() + b" " + payload

    metrics = IngestMetrics()
    try:
        # 1. Concurrent idempotent batch ingestion + conflict rejection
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
        assert await outsider.fetchval("SELECT count(*) FROM titan_ingest.asset") == 0
        assert await reader.fetchval("SELECT count(*) FROM titan_ingest.asset") == 2

        # 2. Durable receipt + v2 event + late-arrival detection
        late_time = now - timedelta(minutes=20)
        receipt_late = await ingest_with_receipt(
            writer, "a", "fw",
            b"\n".join([line("late-1", asset="asset-held", obs=late_time), line("late-2", obs=late_time)]),
            metrics=metrics,
        )
        assert receipt_late["accepted"] == 2 and receipt_late["late_arriving"] == 2
        receipt_v2 = await ingest_with_receipt(writer, "a", "k8s", line_v2(1), metrics=metrics)
        assert receipt_v2["accepted"] == 1 and receipt_v2["status"] == "accepted"

        # 3. Processing checkpoints & bounded replay
        ev_page1, cur1 = await read_events_from_checkpoint(reader, "a", "sec-consumer", until=now + timedelta(seconds=2), limit=200)
        assert len(ev_page1) == 200 and cur1 is not None and cur1["has_more"] is True
        cp1 = await commit_checkpoint(reader, "a", "sec-consumer", cur1)
        assert cp1["events_processed"] == 200
        ev_page2, cur2 = await read_events_from_checkpoint(reader, "a", "sec-consumer", until=now + timedelta(seconds=2), limit=500)
        assert len(ev_page2) == 303 and cur2 is not None and cur2["has_more"] is False
        cp2 = await commit_checkpoint(reader, "a", "sec-consumer", cur2)
        assert cp2["events_processed"] == 503
        # Late events remain independently queryable by processing time
        late_rows = await read_late_events(
            reader, "a",
            received_since=now - timedelta(minutes=10),
            received_until=datetime.now(UTC) + timedelta(minutes=5),
        )
        assert len(late_rows) == 2

        # 4. Read window + analytics + overflow guard
        window = (reader, "a", now - timedelta(seconds=1), now + timedelta(seconds=1))
        verified = await read_events(*window)
        assert len(verified) == 501  # 500 fw + 1 k8s v2
        result = analyze([e for e in verified if e.source == "fw"], "a", now + timedelta(seconds=1))
        assert result["reports"][0]["current"]["denials"] == 500
        assert not result["promotion_eligible"]
        assert await ingest(writer, "a", "fw", line(1)) == 0
        try:
            await read_events(*window, limit=499)
        except OverflowError:
            pass
        else:
            raise AssertionError("silent truncation")

        # 5. Backpressure / storage quota enforcement
        await owner.execute(
            "INSERT INTO titan_ingest.quota(tenant,max_events,max_bytes,max_events_per_minute,retention_days) "
            "VALUES ('a', 504, 10000000, 100000, 30)"
        )
        try:
            await ingest_with_receipt(writer, "a", "fw", line("over-1") + b"\n" + line("over-2"), metrics=metrics)
        except BackpressureError:
            pass
        else:
            raise AssertionError("storage quota not enforced")
        assert metrics.backpressured_batches == 1
        # Raise quota for throughput run
        await owner.execute("UPDATE titan_ingest.quota SET max_events=100000, max_bytes=100000000, max_events_per_minute=100000 WHERE tenant='a'")

        # 6. Source health monitoring
        health = await source_health_summary(reader, "a")
        assert {h["source"]: h["accepted_events"] for h in health} == {"fw": 502, "k8s": 1}

        # 7. Legal hold + retention archival enforcement
        await owner.execute(
            "INSERT INTO titan_ingest.legal_hold(tenant,hold_id,asset,reason,placed_by) "
            "VALUES ('a','hold-1','asset-held','active-investigation','sec-admin')"
        )
        ret = await enforce_retention(
            owner, "a",
            now=datetime.now(UTC) + timedelta(days=35),
            retention_days=30,
        )
        assert ret["held_skipped"] == 1 and ret["purged"] == 502 and ret["archive_sha256"] is not None
        assert await owner.fetchval("SELECT count(*) FROM titan_ingest.event") == 1  # held event preserved!
        assert await owner.fetchval("SELECT count(*) FROM titan_ingest.archive_receipt") == 1

        # 8. Sustained serial throughput run (10,000 events across 20 batches)
        load_start = time.perf_counter()
        for batch in range(1, 21):
            unique = b"\n".join(line(i) for i in range(batch * 500, (batch + 1) * 500))
            assert await ingest(writer, "a", "fw", unique) == 500
        duration = time.perf_counter() - load_start
        rows_per_sec = 10000 / duration
        assert await owner.fetchval("SELECT count(*) FROM titan_ingest.event") == 10001

        # 9. Source revocation immediately hides events via RLS
        await owner.execute("UPDATE titan_ingest.source SET enabled=false")
        assert await reader.fetchval("SELECT count(*) FROM titan_ingest.event") == 0

        summary = {
            "concurrent_retry_seconds": round(elapsed, 4),
            "serial_10k_seconds": round(duration, 4),
            "serial_10k_rows_per_sec": round(rows_per_sec, 1),
            "checkpoint_events_processed": cp2["events_processed"],
            "late_arrivals_recovered": len(late_rows),
            "retention_purged": ret["purged"],
            "retention_held_skipped": ret["held_skipped"],
            "metrics": metrics.snapshot(),
            "passed": True,
        }
        print(f"20 serial batches including signing, {rows_per_sec:.1f} rows/s over {duration:.2f}s")
        print(f"500 unique records, 500 concurrent retries, {elapsed:.3f}s. Isolation, checkpoints, quotas, legal-hold, rollback and revocation passed.")
        return summary
    finally:
        for conn in (writer, retry, reader, outsider, owner):
            await conn.close(timeout=3)


def main() -> dict:
    if not __debug__:
        raise RuntimeError("qualification requires assertions")
    initdb = _pg_bin("initdb")
    pg_ctl = _pg_bin("pg_ctl")
    with tempfile.TemporaryDirectory(dir="/tmp" if os.name == "posix" else None, ignore_cleanup_errors=True) as host:
        db = str(Path(host) / "pg")
        init_cmd = [initdb, "-D", db, "-U", "lab", "-A", "trust", "--locale=C", "-E", "UTF8"]
        if os.name == "posix":
            init_cmd.extend(["--auth-host=reject"])
        subprocess.run(init_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.name == "posix":
            pg_opts = f"-k {host} -h ''"
            target_host, target_port = host, None
        else:
            target_port = _free_port()
            target_host = "127.0.0.1"
            pg_opts = f"-h 127.0.0.1 -p {target_port}"
        subprocess.run([pg_ctl, "-D", db, "-l", str(Path(host) / "log"), "-o", pg_opts, "start"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            summary = asyncio.run(exercise(target_host, target_port))
            if os.getenv("OPSBLAZE_QUALIFY_JSON"):
                Path(os.environ["OPSBLAZE_QUALIFY_JSON"]).write_text(
                    json.dumps(summary, indent=2) + "\n", encoding="utf-8",
                )
            return summary
        finally:
            subprocess.run([pg_ctl, "-D", db, "-m", "fast", "stop"],
                           check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
