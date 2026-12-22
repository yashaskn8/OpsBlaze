"""Phase 12: Native PostgreSQL 16 storage lifecycle, partitioning, rollup & retention qualification.

Exercises and measures on a disposable native PG16 cluster:
1. Slimmed indexes on `titan_ingest.event` vs partitioned `titan_ingest.event_partitioned`
   (daily RANGE partitions on `received` + BRIN + monotonic seq).
2. Bounded hourly rollup computation (`titan_ingest.hourly_rollup`) with SHA-256 integrity.
3. Legal-hold-aware archival & retention purge (`titan_ingest.archive_receipt`) proving
   held evidence is preserved while unheld expired events are archived and reclaimed.
4. Exact heap, index, TOAST, WAL bytes, bytes/event, projected GB/day at 1,000 eps, and
   indexed query latency measurements.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.security_ingest import DOMAIN, SecurityEvent, canonical, ingest_with_receipt
from backend.security_storage import (
    archive_and_purge_respecting_legal_holds,
    compute_hourly_rollups,
    ensure_daily_partitions,
    ensure_storage_lifecycle_schema,
    measure_storage_pressure,
)

OUT_JSON = ROOT / "docs/engineering/TITAN_STORAGE_LIFECYCLE.json"


def _pg_bin(name: str) -> str:
    if os.name == "nt":
        cand = ROOT / f".venv/opsblaze-native/postgresql16/pgsql/bin/{name}.exe"
        if cand.is_file():
            return str(cand)
    found = shutil.which(name)
    if found:
        return found
    for prefix in ("/usr/lib/postgresql/17/bin", "/usr/lib/postgresql/16/bin", "/usr/lib/postgresql/15/bin"):
        cand = Path(prefix) / name
        if cand.is_file():
            return str(cand)
    raise RuntimeError(f"PostgreSQL binary not found: {name}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _run_storage_campaign(host: str, port: int | None) -> dict:
    kw = dict(host=host, database="postgres", timeout=15)
    if port is not None:
        kw["port"] = port
    owner = await asyncpg.connect(user="lab", **kw)
    await owner.execute((ROOT / "scripts/security_ingest.sql").read_text(encoding="utf-8"))
    await ensure_storage_lifecycle_schema(owner)
    now = datetime.now(UTC).replace(microsecond=0)
    partitions = await ensure_daily_partitions(owner, start_day=now - timedelta(days=1), days=5)

    await owner.execute("""
        CREATE ROLE exporter LOGIN NOINHERIT;
        CREATE ROLE analyst LOGIN NOINHERIT;
        GRANT USAGE ON SCHEMA titan_ingest TO exporter, analyst;
        GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter, analyst;
        GRANT INSERT ON titan_ingest.event, titan_ingest.batch, titan_ingest.source_health TO exporter;
        GRANT UPDATE ON titan_ingest.source_health TO exporter;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA titan_ingest TO exporter;
    """)

    tenant = "tenant-storage"
    key_net = Ed25519PrivateKey.generate()
    key_fw = Ed25519PrivateKey.generate()
    for src, kind, key in (("net", "network", key_net), ("fw", "firewall", key_fw)):
        await owner.execute(
            "INSERT INTO titan_ingest.source VALUES ($1,$2,$3,'exporter','analyst',ARRAY['api','db'],$4,true)",
            tenant, src, kind, key.public_key().public_bytes_raw(),
        )

    writer = await asyncpg.connect(user="exporter", **kw)
    try:
        # Record WAL LSN before seeding so we measure exact WAL delta bytes
        wal_before = int(await owner.fetchval("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')"))
        # Ingest 10,000 realistic events across 2 sources (8,000 net + 2,000 fw)
        total_events = 10_000
        for b in range(total_events // 200):
            src = "fw" if b < 10 else "net"
            key = key_fw if src == "fw" else key_net
            lines = []
            for i in range(b * 200, (b + 1) * 200):
                if src == "fw":
                    ev = SecurityEvent(
                        version=1, tenant=tenant, source="fw", event_id=f"fw-{i}",
                        asset="api", kind="firewall", observed=now - timedelta(seconds=(i % 120)),
                        action="deny", outcome="failure",
                    )
                else:
                    ev = SecurityEvent(
                        version=1, tenant=tenant, source="net", event_id=f"net-{i}",
                        asset="api", kind="network", observed=now - timedelta(seconds=(i % 120)),
                        action="flow", outcome="success", peer="db",
                        bytes_sent=2048 + (i % 1024), connections=12, latency_ms=15.0, loss_ratio=0.0,
                    )
                body = canonical(ev)
                lines.append(key.sign(DOMAIN + body).hex().encode("ascii") + b" " + body)
            await ingest_with_receipt(writer, tenant, src, b"\n".join(lines))

        # Mirror the same 10,000 rows into daily-partitioned table to compare storage & query latency
        await owner.execute("""
            INSERT INTO titan_ingest.event_partitioned
                (tenant, source, event_id, observed, digest, payload, signature, received, late_arrival)
            SELECT tenant, source, event_id, observed, digest, payload, signature, received, late_arrival
            FROM titan_ingest.event
        """)
        await owner.execute("VACUUM ANALYZE titan_ingest.event")
        await owner.execute("VACUUM ANALYZE titan_ingest.event_partitioned")

        # Measure exact storage pressure (table, index, WAL delta, decimal GB & binary GiB)
        ev_pressure = await measure_storage_pressure(owner, table_name="titan_ingest.event")
        part_pressure = await measure_storage_pressure(owner, table_name="titan_ingest.event_partitioned")
        wal_delta_bytes = max(0, ev_pressure["wal_lsn_bytes"] - wal_before)

        # Verify concurrent ingestion + hourly rollup computation without deadlocks or loss
        concurrent_extra = 200
        extra_lines = []
        for i in range(total_events, total_events + concurrent_extra):
            ev = SecurityEvent(
                version=1, tenant=tenant, source="net", event_id=f"conc-{i}",
                asset="api", kind="network", observed=now, action="flow", outcome="success",
                peer="db", bytes_sent=2048, connections=10, latency_ms=12.0, loss_ratio=0.0,
            )
            body = canonical(ev)
            extra_lines.append(key_net.sign(DOMAIN + body).hex().encode("ascii") + b" " + body)
        rec_conc, rollup = await asyncio.gather(
            ingest_with_receipt(writer, tenant, "net", b"\n".join(extra_lines)),
            compute_hourly_rollups(
                owner, tenant=tenant, window_start=now - timedelta(hours=2), window_end=now + timedelta(hours=1)
            ),
        )
        assert rec_conc["accepted"] == concurrent_extra, rec_conc
        # Finalize rollup including concurrent extra rows
        rollup = await compute_hourly_rollups(
            owner, tenant=tenant, window_start=now - timedelta(hours=2), window_end=now + timedelta(hours=1)
        )
        rollup_pressure = await measure_storage_pressure(owner, table_name="titan_ingest.hourly_rollup")

        # Measure indexed query latency on both tables
        t0 = time.perf_counter()
        q_cnt = await owner.fetchval(
            "SELECT count(*) FROM titan_ingest.event WHERE tenant=$1 AND seq > 5000", tenant
        )
        seq_query_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        t1 = time.perf_counter()
        qp_cnt = await owner.fetchval(
            "SELECT count(*) FROM titan_ingest.event_partitioned WHERE tenant=$1 AND received >= $2",
            tenant, now - timedelta(hours=1),
        )
        part_query_ms = round((time.perf_counter() - t1) * 1000.0, 3)

        # Capture pg_dump backup size before retention purge for full storage + backup accounting
        pg_dump = _pg_bin("pg_dump")
        dump_args = [pg_dump, "-h", host, "-U", "lab", "-d", "postgres"]
        if port is not None:
            dump_args.extend(["-p", str(port)])
        dump_out = subprocess.run(dump_args, check=True, capture_output=True).stdout
        backup_dump_bytes = len(dump_out)

        # Place active legal hold on `fw` source (2,000 events) and run retention archival+purge!
        await owner.execute(
            "INSERT INTO titan_ingest.legal_hold (tenant, hold_id, source, reason, placed_by, active) "
            "VALUES ($1,'hold-fw-01','fw','Active forensic preservation','sec-counsel',true)",
            tenant,
        )
        archive = await archive_and_purge_respecting_legal_holds(
            owner, tenant=tenant, archive_id="arch-2026-12-22-01", cutoff=now + timedelta(hours=1)
        )
        await owner.execute("VACUUM FULL titan_ingest.event")
        post_purge_pressure = await measure_storage_pressure(owner, table_name="titan_ingest.event")

        assert q_cnt == 5000 + concurrent_extra, q_cnt
        assert qp_cnt == total_events, qp_cnt
        assert rollup["events_summarized"] == total_events + concurrent_extra, rollup
        assert archive["archived_and_purged_events"] == 8000 + concurrent_extra, archive
        assert archive["held_events_preserved"] == 2000, archive
        assert post_purge_pressure["row_count"] == 2000, post_purge_pressure

        return {
            "schema_version": "titan-storage-lifecycle/v2",
            "partitions_created": partitions,
            "events_seeded": total_events + concurrent_extra,
            "concurrent_ingest_and_rollup_verified": True,
            "event_table_optimized_indexes": ev_pressure,
            "partitioned_table_daily_range": part_pressure,
            "wal_and_backup_overhead": {
                "wal_bytes_generated_for_seed": wal_delta_bytes,
                "wal_bytes_per_event": round(wal_delta_bytes / total_events, 1),
                "pg_dump_backup_bytes": backup_dump_bytes,
                "pg_dump_bytes_per_event": round(backup_dump_bytes / (total_events + concurrent_extra), 1),
            },
            "hourly_rollup_summary": {**rollup, "storage": rollup_pressure},
            "query_latency_ms": {
                "seq_indexed_scan": seq_query_ms,
                "partition_pruned_brin_10000_rows": part_query_ms,
            },
            "retention_and_legal_hold": archive,
            "post_purge_event_table": post_purge_pressure,
            "reclaimed_bytes_after_vacuum": ev_pressure["total_bytes"] - post_purge_pressure["total_bytes"],
            "all_invariants_passed": True,
        }
    finally:
        await writer.close(timeout=3)
        await owner.close(timeout=3)


def main() -> None:
    initdb = _pg_bin("initdb")
    pg_ctl = _pg_bin("pg_ctl")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as host:
        db = str(Path(host) / "pg")
        subprocess.run([initdb, "-D", db, "-U", "lab", "-A", "trust", "--locale=C", "-E", "UTF8"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.name == "posix":
            target_host, target_port = host, None
            pg_opts = f"-k {host} -h ''"
        else:
            target_host, target_port = "127.0.0.1", _free_port()
            pg_opts = f"-h 127.0.0.1 -p {target_port}"
        subprocess.run([pg_ctl, "-D", db, "-l", str(Path(host) / "log"), "-o", pg_opts, "start"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            report = asyncio.run(_run_storage_campaign(target_host, target_port))
        finally:
            subprocess.run([pg_ctl, "-D", db, "-m", "fast", "stop"],
                           check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    ev = report["event_table_optimized_indexes"]
    pt = report["partitioned_table_daily_range"]
    ar = report["retention_and_legal_hold"]
    print(
        f"Storage Lifecycle PASSED: event={ev['bytes_per_event']} B/ev "
        f"({ev['projected_gb_per_day_decimal_at_1000_eps']} GB dec / {ev['projected_gib_per_day_binary_at_1000_eps']} GiB bin @1k eps), "
        f"partitioned={pt['bytes_per_event']} B/ev ({pt['projected_gb_per_day_decimal_at_1000_eps']} GB / {pt['projected_gib_per_day_binary_at_1000_eps']} GiB), "
        f"purged={ar['archived_and_purged_events']}, legal_hold_preserved={ar['held_events_preserved']}, "
        f"reclaimed={round(report['reclaimed_bytes_after_vacuum'] / (1024 * 1024), 2)}MiB"
    )


if __name__ == "__main__":
    main()
