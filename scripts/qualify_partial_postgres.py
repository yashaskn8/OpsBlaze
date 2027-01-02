"""Genuine lock vs sham on a disposable local cluster; no supplied connection is accepted.

Run from the repository root with PostgreSQL binaries on PATH:
    python -m scripts.qualify_partial_postgres
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import asyncpg
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.probes.read_only_collectors import collect_postgres_observation
from tests.native_cluster import isolated_database, migrated_cluster


async def _exercise(url: str) -> list[dict]:
    results = []
    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    database = dsn.rsplit("/", 1)[1]
    blocker = await asyncpg.connect(dsn=dsn)
    waiter = await asyncpg.connect(dsn=dsn)
    engine = create_async_engine(url)
    try:
        for key, should_block in enumerate((False, True, True, False), 100):
            async with blocker.transaction():
                blocker_key = key if should_block else -key
                await blocker.execute("SELECT pg_advisory_xact_lock($1::bigint)", blocker_key)
                task = asyncio.create_task(waiter.execute("SELECT pg_advisory_xact_lock($1::bigint)", key))
                try:
                    async with asyncio.timeout(5):
                        while should_block and not await blocker.fetchval(
                            "SELECT $1::integer = ANY(pg_blocking_pids($2::integer))",
                            blocker.get_server_pid(), waiter.get_server_pid(),
                        ):
                            await asyncio.sleep(.01)
                        if not should_block:
                            await task
                    now = datetime.now(UTC)
                    async with AsyncSession(engine) as session:
                        direct = await collect_postgres_observation(session, service="ledger-db", expected_database=database, now=now)
                    assert direct.availability == "OBSERVED", direct.payload.get("reason")
                    old = now - timedelta(hours=3)
                    missing = build_evidence_record(source_kind="service_health", target_service="unseen-sibling",
                                                    source_id="test-sibling", observed_at=old, ingested_at=old,
                                                    payload={"status_code": 200, "healthy": True})
                    baseline = analyze_operational_evidence([direct, missing], now=now)
                    out = analyze_operational_evidence([direct, missing], now=now, include_compositional_findings=True)
                    local = out.evidence_summary["compositional_findings"]["supported_local_findings"]
                    found = {(row["service"], row["effect"]) for row in local}
                    expected = {("ledger-db", "lock_acquisition_delays_observed_database_work")} if should_block else set()
                    assert found == expected
                    assert baseline.decision == out.decision == "ABSTAIN"
                    assert not out.root_causes and not out.recommendations
                    results.append({"paired_control": key, "blocking": should_block,
                                    "incumbent_hypothesis": any(h.service == "ledger-db" and h.fault_class == "database_contention"
                                                                for h in baseline.hypotheses),
                                    "incumbent_released_roots": len(baseline.root_causes),
                                    "supported_local_effect": bool(local), "candidate_decision": out.decision})
                finally:
                    # Cancelling the test statement frees the waiter's session without external effects.
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
    finally:
        await asyncio.gather(waiter.close(), blocker.close(), engine.dispose())
    return results


if __name__ == "__main__":
    with migrated_cluster() as cluster, isolated_database(cluster) as urls:
        print(json.dumps(asyncio.run(_exercise(urls["OPSBLAZE_DATABASE_URL"])), sort_keys=True))
