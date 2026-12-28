"""Native disposable PostgreSQL proof of receipt-bounded reads and visible-prefix pagination.

No external database or application is accessed. The hidden uncommitted sequence
limitation is deliberately exercised as negative evidence, not claimed fixed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_analytics import analyze
from backend.security_ingest import (
    DOMAIN_V2,
    SecurityEventV2,
    canonical,
    commit_checkpoint,
    read_events,
    read_events_from_checkpoint,
    read_events_receipt_bounded,
)
from scripts.qualify_security_ingest import _pg_bin


async def exercise(host: str) -> dict:
    async def connect(user: str):
        return await asyncpg.connect(host=host, user=user, database="postgres", timeout=5)

    owner = await connect("lab")
    try:
        await owner.execute(Path("scripts/security_ingest.sql").read_text(encoding="utf-8"))
        await owner.execute("""
            CREATE ROLE exporter LOGIN NOINHERIT;
            CREATE ROLE analyst LOGIN NOINHERIT;
            CREATE ROLE unrelated LOGIN NOINHERIT;
            GRANT USAGE ON SCHEMA titan_ingest TO exporter,analyst,unrelated;
            GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter,analyst,unrelated;
            GRANT INSERT ON titan_ingest.event,titan_ingest.batch TO exporter;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA titan_ingest TO exporter;
            GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO analyst;
        """)
        tenants = ("visible", "lag", "historical", "hidden")
        keys = {tenant: Ed25519PrivateKey.generate() for tenant in tenants}
        digests = {tenant: hashlib.sha256(tenant.encode()).digest() for tenant in tenants}
        for tenant, key in keys.items():
            await owner.execute("""
                INSERT INTO titan_ingest.source VALUES
                ($1,'metrics','metric','exporter','analyst',ARRAY['asset'],$2,true)
            """, tenant, key.public_key().public_bytes_raw())
            await owner.execute("""
                INSERT INTO titan_ingest.batch(tenant,source,digest,key_pin)
                VALUES($1,'metrics',$2,$3)
            """, tenant, digests[tenant], hashlib.sha256(key.public_key().public_bytes_raw()).digest())
        writer, other_writer, reader, outsider = await asyncio.gather(
            connect("exporter"), connect("exporter"), connect("analyst"), connect("unrelated")
        )
        try:
            async def add(conn, tenant, event_id, observed, received, *, failure=False):
                event = SecurityEventV2(
                    version=2, tenant=tenant, source="metrics", event_id=event_id,
                    observed=observed, asset="asset", kind="metric",
                    action="degradation" if failure else "recovery",
                    outcome="failure" if failure else "success",
                )
                body = canonical(event)
                return await conn.fetchval("""
                    INSERT INTO titan_ingest.event
                      (tenant,source,digest,event_id,observed,payload,signature,received)
                    VALUES($1,'metrics',$2,$3,$4,$5,$6,$7) RETURNING seq
                """, tenant, digests[tenant], event_id, observed, body,
                    keys[tenant].sign(DOMAIN_V2 + body), received)

            clock = await owner.fetchval("SELECT clock_timestamp()")
            end = datetime.fromtimestamp(int(clock.timestamp()) // 300 * 300 - 3600, UTC)
            # seq2 is visible and newer than the observation cutoff, seq3 is
            # visible but its observation is earlier. The prior implementation
            # would filter out seq2, advance to seq3, and lose seq2 permanently.
            await add(writer, "visible", "first", end - timedelta(seconds=30), end - timedelta(seconds=10))
            await add(writer, "visible", "blocked", end + timedelta(seconds=1), end + timedelta(seconds=5))
            await add(writer, "visible", "late", end - timedelta(seconds=40), end + timedelta(seconds=10))
            first, cursor = await read_events_from_checkpoint(reader, "visible", "worker", until=end)
            assert [event.event_id for event in first] == ["first"]
            assert cursor["blocked_by_cutoff"] and not cursor["has_more"]
            committed = await commit_checkpoint(reader, "visible", "worker", cursor)
            retry = await commit_checkpoint(reader, "visible", "worker", cursor)
            assert retry == committed and committed["events_processed"] == 1
            later, cursor2 = await read_events_from_checkpoint(
                reader, "visible", "worker", until=end + timedelta(minutes=1)
            )
            assert [event.event_id for event in later] == ["blocked", "late"]
            assert (await commit_checkpoint(reader, "visible", "worker", cursor2))["events_processed"] == 3

            # Concurrent consumers of the SAME logical checkpoint cannot double
            # account a stale overlapping page; it must be reread.
            _, small = await read_events_from_checkpoint(
                reader, "visible", "overlap", until=end + timedelta(minutes=1), limit=1
            )
            _, large = await read_events_from_checkpoint(
                reader, "visible", "overlap", until=end + timedelta(minutes=1), limit=10
            )
            await commit_checkpoint(reader, "visible", "overlap", small)
            try:
                await commit_checkpoint(reader, "visible", "overlap", large)
                raise AssertionError("overlapping cursor accepted")
            except ValueError as exc:
                assert "non-monotonic" in str(exc)
            try:
                await commit_checkpoint(reader, "visible", "absent", {**cursor2, "consumer": "absent"})
                raise AssertionError("stale cursor inserted absent checkpoint")
            except ValueError as exc:
                assert "non-monotonic" in str(exc)
            subsequent, recovered = await read_events_from_checkpoint(
                reader, "visible", "overlap", until=end + timedelta(minutes=1), limit=10
            )
            assert len(subsequent) == 2
            assert (await commit_checkpoint(reader, "visible", "overlap", recovered))["events_processed"] == 3

            now = await owner.fetchval("SELECT clock_timestamp()")
            await add(writer, "lag", "recent", now - timedelta(seconds=180), now - timedelta(seconds=1))
            await add(writer, "lag", "older-receipt", now - timedelta(seconds=180), now - timedelta(seconds=120))
            empty, no_cursor = await read_events_from_checkpoint(
                reader, "lag", "worker", until=now, safe_lag_ms=60000
            )
            assert empty == [] and no_cursor is None
            ready, ready_cursor = await read_events_from_checkpoint(
                reader, "lag", "worker", until=now, safe_lag_ms=0
            )
            assert [event.event_id for event in ready] == ["recent", "older-receipt"]
            assert (await commit_checkpoint(reader, "lag", "worker", ready_cursor))["events_processed"] == 2

            for i in range(48):
                observed = end - timedelta(minutes=5 * (48 - i))
                await add(writer, "historical", f"e-{i}", observed, observed + timedelta(seconds=1))
            await add(writer, "historical", "after-cutoff", end - timedelta(seconds=30),
                      end + timedelta(seconds=1), failure=True)
            legacy = await read_events(reader, "historical", end - timedelta(hours=4), end)
            bounded, provenance = await read_events_receipt_bounded(
                reader, "historical", end - timedelta(hours=4), end, received_before=end
            )
            assert len(legacy) == 49 and len(bounded) == len(provenance["received_times"]) == 48
            old_signals = analyze(legacy, "historical", end)["reports"][0]["signals"]
            bounded_signals = analyze(bounded, "historical", end)["reports"][0]["signals"]
            assert "service_degradation" in old_signals and bounded_signals == []
            assert provenance["historical_commit_availability_verified"] is False
            assert await outsider.fetchval("SELECT count(*) FROM titan_ingest.event") == 0

            # Negative evidence: BIGSERIAL allocation precedes the transaction
            # commit. The visible-prefix correction cannot see an uncommitted row.
            async with writer.transaction():
                await add(writer, "hidden", "uncommitted-first", end - timedelta(seconds=45),
                          end - timedelta(seconds=15))
                await add(other_writer, "hidden", "committed-second", end - timedelta(seconds=40),
                          end - timedelta(seconds=10))
                visible, hidden_cursor = await read_events_from_checkpoint(
                    reader, "hidden", "worker", until=end
                )
                first_visible_ids = [event.event_id for event in visible]
                assert first_visible_ids in ([], ["committed-second"])
                if hidden_cursor is not None:
                    await commit_checkpoint(reader, "hidden", "worker", hidden_cursor)
            later_hidden, _ = await read_events_from_checkpoint(reader, "hidden", "worker", until=end)
            later_hidden_ids = [event.event_id for event in later_hidden]
            hidden_gap = "uncommitted-first" not in first_visible_ids + later_hidden_ids
            assert await owner.fetchval(
                "SELECT count(*) FROM titan_ingest.event WHERE tenant='hidden'"
            ) == 2
            return {
                "scope": "disposable native PostgreSQL, controlled synthetic signed observations, RLS reader",
                "postgres_version": await owner.fetchval("SHOW server_version"),
                "visible_observation_cutoff_recovered": 3,
                "visible_receipt_lag_recovered": 2,
                "exact_retry_count_unchanged": retry["events_processed"],
                "stale_overlap_rejected": True,
                "absent_checkpoint_stale_cursor_rejected": True,
                "historical_legacy_returned": len(legacy),
                "historical_receipt_bounded_returned": len(bounded),
                "historical_legacy_signals": old_signals,
                "historical_receipt_bounded_signals": bounded_signals,
                "unauthorized_reader_rows": 0,
                "hidden_uncommitted_gap_still_reproduced": hidden_gap,
                "zero_loss_concurrency_claim": False,
                "effect_authorized": False,
            }
        finally:
            for conn in (writer, other_writer, reader, outsider):
                await conn.close(timeout=3)
    finally:
        await owner.close(timeout=3)


def main() -> None:
    if not __debug__ or os.name != "posix":
        raise RuntimeError("qualification requires assertions and local Unix sockets")
    initdb, pg_ctl = _pg_bin("initdb"), _pg_bin("pg_ctl")
    with tempfile.TemporaryDirectory(prefix="checkpoint-visibility-", dir="/tmp") as root:
        db = str(Path(root) / "db")
        subprocess.run([initdb, "-D", db, "-U", "lab", "-A", "trust",
                        "--auth-host=reject", "--locale=C", "-E", "UTF8"], check=True,
                       stdout=subprocess.DEVNULL)
        log_path = Path(root) / "pg.log"
        try:
            subprocess.run([pg_ctl, "-D", db, "-l", str(log_path),
                            "-o", f"-k {root} -h ''", "start"], check=True, stdout=subprocess.DEVNULL)
        except subprocess.CalledProcessError as exc:
            detail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:] if log_path.exists() else ""
            raise RuntimeError(f"disposable PostgreSQL startup failed: {detail}") from exc
        try:
            result = asyncio.run(exercise(root))
            print(json.dumps(result, indent=2, sort_keys=True))
        finally:
            subprocess.run([pg_ctl, "-D", db, "-m", "fast", "stop"],
                           check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
