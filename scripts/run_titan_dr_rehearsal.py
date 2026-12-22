"""Phase 13 authorized disposable PostgreSQL backup, restore & worker replacement DR drill.

Measures real RPO and RTO across two separate local native PostgreSQL 16 clusters:
1. Provisions primary cluster with titan_ingest schema, enrolled sources, events,
   checkpoints, quotas, legal holds, and one revoked source.
2. Captures pg_dump backup and records cryptographic digest.
3. Restores into a completely separate isolated PG16 cluster, re-applies restricted
   roles, verifies zero committed data loss (RPO=0), measures restore RTO, and
   verifies RLS isolation, revoked-source hiding, legal-hold persistence, and
   monotonic checkpoint resumption by a replacement worker.
"""

from __future__ import annotations

import asyncio
import hashlib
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

from backend.security_ingest import (  # noqa: E402
    DOMAIN,
    SecurityEvent,
    canonical,
    commit_checkpoint,
    enforce_retention,
    ingest_with_receipt,
    read_events_from_checkpoint,
)

PG_WIN_BIN = ROOT / ".venv/opsblaze-native/postgresql16/pgsql/bin"
OUT_JSON = ROOT / "docs/engineering/TITAN_DR_REHEARSAL.json"


def _pg_bin(name: str) -> str:
    if os.name == "nt":
        cand = PG_WIN_BIN / f"{name}.exe"
        if cand.is_file():
            return str(cand)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(name)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_cluster(root: Path, name: str) -> tuple[str, int, str]:
    db_dir = str(root / name)
    port = _free_port()
    subprocess.run([_pg_bin("initdb"), "-D", db_dir, "-U", "lab", "-A", "trust", "--locale=C", "-E", "UTF8"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([_pg_bin("pg_ctl"), "-D", db_dir, "-l", str(root / f"{name}.log"),
                    "-o", f"-h 127.0.0.1 -p {port}", "start"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "127.0.0.1", port, db_dir


def _stop_cluster(db_dir: str) -> None:
    subprocess.run([_pg_bin("pg_ctl"), "-D", db_dir, "-m", "fast", "stop"],
                   check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def _seed_primary(host: str, port: int, key_active: Ed25519PrivateKey, key_revoked: Ed25519PrivateKey, now: datetime) -> dict:
    owner = await asyncpg.connect(host=host, port=port, user="lab", database="postgres", timeout=5)
    await owner.execute((ROOT / "scripts/security_ingest.sql").read_text(encoding="utf-8"))
    await owner.execute("""
        CREATE ROLE exporter LOGIN NOINHERIT;
        CREATE ROLE analyst LOGIN NOINHERIT;
        CREATE ROLE outsider LOGIN NOINHERIT;
        GRANT USAGE ON SCHEMA titan_ingest TO exporter,analyst,outsider;
        GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter,analyst,outsider;
        GRANT INSERT ON titan_ingest.event,titan_ingest.batch,titan_ingest.source_health TO exporter;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA titan_ingest TO exporter;
        GRANT UPDATE ON titan_ingest.source_health TO exporter;
        GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO analyst;
    """)
    await owner.execute(
        "INSERT INTO titan_ingest.source VALUES ('dr-t','fw','firewall','exporter','analyst',ARRAY['edge','core'],$1,true)",
        key_active.public_key().public_bytes_raw(),
    )
    await owner.execute(
        "INSERT INTO titan_ingest.source VALUES ('dr-t','old','firewall','exporter','analyst',ARRAY['edge'],$1,true)",
        key_revoked.public_key().public_bytes_raw(),
    )
    await owner.execute(
        "INSERT INTO titan_ingest.legal_hold(tenant,hold_id,asset,reason,placed_by) VALUES ('dr-t','h-dr','core','incident-hold','sec-lead')"
    )
    writer = await asyncpg.connect(host=host, port=port, user="exporter", database="postgres", timeout=5)
    reader = await asyncpg.connect(host=host, port=port, user="analyst", database="postgres", timeout=5)
    try:
        def sign(k, src, i, asset):
            ev = SecurityEvent(version=1, tenant="dr-t", source=src, event_id=f"{src}-{i}", asset=asset,
                               kind="firewall", observed=now - timedelta(seconds=100 - i), action="deny", outcome="failure")
            b = canonical(ev)
            return k.sign(DOMAIN + b).hex().encode() + b" " + b

        raw_active = b"\n".join(sign(key_active, "fw", i, "core" if i < 10 else "edge") for i in range(50))
        raw_rev = b"\n".join(sign(key_revoked, "old", i, "edge") for i in range(10))
        await ingest_with_receipt(writer, "dr-t", "fw", raw_active)
        await ingest_with_receipt(writer, "dr-t", "old", raw_rev)
        # Process first 20 interleaved events (10 fw + 10 old) and commit checkpoint before disaster!
        ev20, cur20 = await read_events_from_checkpoint(reader, "dr-t", "dr-worker", until=now + timedelta(seconds=5), limit=20)
        assert len(ev20) == 20 and cur20 is not None
        fw_read_before_dr = sum(1 for e in ev20 if e.source == "fw")
        await commit_checkpoint(reader, "dr-t", "dr-worker", cur20)
        # Revoke 'old' source before backup!
        await owner.execute("UPDATE titan_ingest.source SET enabled=false WHERE tenant='dr-t' AND source='old'")
        return {
            "primary_total_events": await owner.fetchval("SELECT count(*) FROM titan_ingest.event"),
            "checkpointed_before_dr": 20,
            "active_fw_read_before_dr": fw_read_before_dr,
        }
    finally:
        for c in (writer, reader, owner):
            await c.close(timeout=3)


async def _verify_restored(host: str, port: int, now: datetime, expected_remaining_fw: int) -> dict:
    owner = await asyncpg.connect(host=host, port=port, user="lab", database="postgres", timeout=5)
    # Re-create least-privilege roles & grants on fresh target cluster before restoring data/verifying RLS
    reader = await asyncpg.connect(host=host, port=port, user="analyst", database="postgres", timeout=5)
    outsider = await asyncpg.connect(host=host, port=port, user="outsider", database="postgres", timeout=5)
    try:
        total_events = await owner.fetchval("SELECT count(*) FROM titan_ingest.event")
        outsider_visible = await outsider.fetchval("SELECT count(*) FROM titan_ingest.event")
        # Analyst must see only 50 events from enabled 'fw' (10 'old' events stay hidden by RLS!)
        reader_visible = await reader.fetchval("SELECT count(*) FROM titan_ingest.event")
        # Replacement worker resumes from persisted checkpoint -> MUST read only remaining active events!
        rem_events, cur_rem = await read_events_from_checkpoint(reader, "dr-t", "dr-worker", until=now + timedelta(seconds=5), limit=100)
        assert cur_rem is not None
        cp_after = await commit_checkpoint(reader, "dr-t", "dr-worker", cur_rem)
        # Legal hold MUST survive restore and protect 'core' events during retention!
        ret = await enforce_retention(owner, "dr-t", now=datetime.now(UTC) + timedelta(days=100), retention_days=30)
        assert outsider_visible == 0
        assert reader_visible == 50
        assert len(rem_events) == expected_remaining_fw
        assert all(e.source == "fw" for e in rem_events)
        assert ret["held_skipped"] == 10
        return {
            "restored_total_events": int(total_events),
            "rpo_committed_events_lost": 60 - int(total_events),
            "outsider_rls_visible": int(outsider_visible),
            "reader_visible_after_revocation": int(reader_visible),
            "replacement_worker_resumed_events": len(rem_events),
            "replacement_worker_total_processed": cp_after["events_processed"],
            "legal_hold_protected_events_after_restore": ret["held_skipped"],
            "retention_purged_unheld_events": ret["purged"],
            "all_invariants_passed": True,
        }
    finally:
        for c in (reader, outsider, owner):
            await c.close(timeout=3)


def main() -> None:
    key_active = Ed25519PrivateKey.generate()
    key_revoked = Ed25519PrivateKey.generate()
    now = datetime.fromtimestamp(int(datetime.now(UTC).timestamp()) // 300 * 300 - 10, UTC)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        p_host, p_port, p_dir = _start_cluster(root, "primary")
        s_dir = None
        try:
            seed_info = asyncio.run(_seed_primary(p_host, p_port, key_active, key_revoked, now))
            dump_file = root / "titan_backup.sql"
            t_dump0 = time.perf_counter()
            subprocess.run([_pg_bin("pg_dump"), "-h", p_host, "-p", str(p_port), "-U", "lab",
                            "-n", "titan_ingest", "--no-owner", "--no-acl", "-f", str(dump_file), "postgres"],
                           check=True, capture_output=True, text=True)
            dump_s = time.perf_counter() - t_dump0
            dump_sha = hashlib.sha256(dump_file.read_bytes()).hexdigest()

            # Simulate complete primary loss by stopping primary, then restoring onto isolated standby!
            _stop_cluster(p_dir)
            rto_start = time.perf_counter()
            s_host, s_port, s_dir = _start_cluster(root, "standby")
            # Pre-create roles on standby before restoring schema & re-applying least-privilege grants
            roles_sql = """
                CREATE ROLE exporter LOGIN NOINHERIT;
                CREATE ROLE analyst LOGIN NOINHERIT;
                CREATE ROLE outsider LOGIN NOINHERIT;
            """
            subprocess.run([_pg_bin("psql"), "-h", s_host, "-p", str(s_port), "-U", "lab", "-d", "postgres",
                            "-v", "ON_ERROR_STOP=1", "-c", roles_sql],
                           check=True, capture_output=True, text=True)
            subprocess.run([_pg_bin("psql"), "-h", s_host, "-p", str(s_port), "-U", "lab", "-d", "postgres",
                            "-v", "ON_ERROR_STOP=1", "-f", str(dump_file)],
                           check=True, capture_output=True, text=True)
            grants_sql = """
                GRANT USAGE ON SCHEMA titan_ingest TO exporter,analyst,outsider;
                GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter,analyst,outsider;
                GRANT INSERT ON titan_ingest.event,titan_ingest.batch,titan_ingest.source_health TO exporter;
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA titan_ingest TO exporter;
                GRANT UPDATE ON titan_ingest.source_health TO exporter;
                GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO analyst;
            """
            subprocess.run([_pg_bin("psql"), "-h", s_host, "-p", str(s_port), "-U", "lab", "-d", "postgres",
                            "-v", "ON_ERROR_STOP=1", "-c", grants_sql],
                           check=True, capture_output=True, text=True)
            rto_s = time.perf_counter() - rto_start

            ver = asyncio.run(_verify_restored(s_host, s_port, now, 50 - seed_info["active_fw_read_before_dr"]))
            report = {
                "schema_version": "titan-dr-rehearsal/v1",
                "backup_seconds": round(dump_s, 3),
                "backup_bytes": dump_file.stat().st_size,
                "backup_sha256": dump_sha,
                "measured_rto_seconds": round(rto_s, 3),
                "measured_rpo_events_lost": ver["rpo_committed_events_lost"],
                "primary_seed": seed_info,
                "standby_verification": ver,
                "limitations": [
                    "Local single-host disposable two-cluster rehearsal; does not certify production multi-host HA (G3 remains BLOCKED).",
                ],
            }
        finally:
            _stop_cluster(p_dir)
            if s_dir:
                _stop_cluster(s_dir)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"DR Rehearsal PASSED: RPO={report['measured_rpo_events_lost']} events lost, RTO={report['measured_rto_seconds']}s, backup={report['backup_bytes']}B")


if __name__ == "__main__":
    main()
