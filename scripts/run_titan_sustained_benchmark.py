"""Phase 11 sustained Python + native PostgreSQL 16 ingestion & analytics performance benchmark.

Measures continuous ingestion + checkpoint replay + correlation + RCA + forecasting
at 100 events/s, 1,000 events/s, and peak burst with real native PostgreSQL 16.
Includes cProfile hotspot accounting, RSS memory, PG storage growth, duplicate
handling, tenant fairness, and interruption/recovery verification.
"""

from __future__ import annotations

import asyncio
import cProfile
import io
import json
import os
import platform
import pstats
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.security_analytics import analyze  # noqa: E402
from backend.security_ingest import (  # noqa: E402
    DOMAIN,
    FairTenantScheduler,
    IngestMetrics,
    SecurityEvent,
    canonical,
    commit_checkpoint,
    ingest_with_receipt,
    read_events_from_checkpoint,
)
from backend.security_rca import graph_pin  # noqa: E402

PG_WIN_BIN = ROOT / ".venv/opsblaze-native/postgresql16/pgsql/bin"
OUT_JSON = ROOT / "docs/engineering/TITAN_SUSTAINED_PERFORMANCE.json"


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


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return round(sorted_vals[min(len(sorted_vals) - 1, max(0, int(q * len(sorted_vals)) - 1))], 3)


async def _run_workload(host: str, port: int | None) -> dict:
    async def connect(user: str):
        kw = dict(host=host, user=user, database="postgres", timeout=5)
        if port is not None:
            kw["port"] = port
        return await asyncpg.connect(**kw)

    owner = await connect("lab")
    await owner.execute((ROOT / "scripts/security_ingest.sql").read_text(encoding="utf-8"))
    await owner.execute("""
        CREATE ROLE exporter LOGIN NOINHERIT;
        CREATE ROLE analyst LOGIN NOINHERIT;
        GRANT USAGE ON SCHEMA titan_ingest TO exporter,analyst;
        GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter,analyst;
        GRANT INSERT ON titan_ingest.event,titan_ingest.batch,titan_ingest.source_health TO exporter;
        GRANT UPDATE ON titan_ingest.source_health TO exporter;
        GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO analyst;
    """)

    tenants = ["t-alpha", "t-beta", "t-gamma", "t-delta"]
    keys = {t: Ed25519PrivateKey.generate() for t in tenants}
    for t in tenants:
        await owner.execute(
            "INSERT INTO titan_ingest.source VALUES ($1,'net','network','exporter','analyst',ARRAY['api','db'],$2,true)",
            t, keys[t].public_key().public_bytes_raw(),
        )

    writer_pool = await asyncio.gather(*(connect("exporter") for _ in range(4)))
    reader = await connect("analyst")

    now = datetime.fromtimestamp(int(datetime.now(UTC).timestamp()) // 300 * 300 - 5, UTC)

    def make_signed_batch(tenant: str, prefix: str, count: int, start_idx: int) -> bytes:
        k = keys[tenant]
        lines = []
        for i in range(start_idx, start_idx + count):
            ev = SecurityEvent(
                version=1, tenant=tenant, source="net", event_id=f"{prefix}-{i}",
                asset="api" if i % 2 == 0 else "db", kind="network",
                observed=now - timedelta(seconds=(i % 240)), action="flow",
                outcome="failure" if i % 10 == 0 else "success",
                peer="db" if i % 2 == 0 else "api",
                bytes_sent=1024 + (i % 4096), connections=5 + (i % 20),
                latency_ms=12.0 + (i % 50), loss_ratio=0.15 if i % 25 == 0 else 0.0,
            )
            body = canonical(ev)
            lines.append(k.sign(DOMAIN + body).hex().encode("ascii") + b" " + body)
        return b"\n".join(lines)

    db_size_before = await owner.fetchval("SELECT pg_database_size('postgres')")
    results: dict[str, dict] = {}
    profiler = cProfile.Profile()
    tracemalloc.start()

    try:
        # Profile A: 100 events/s paced over 5s across 4 tenants (with 10% duplicate replay)
        async def run_paced(name: str, target_eps: int, duration_s: int, batch_sz: int):
            metrics = IngestMetrics()
            sched = FairTenantScheduler(max_queue_per_tenant=512, max_total_queued=2048)
            total_target = target_eps * duration_s
            n_batches = total_target // batch_sz
            for b in range(n_batches):
                t = tenants[b % len(tenants)]
                sched.enqueue(t, (f"{name}-b{b}", b * batch_sz))

            # Pre-sign batches to separate pure pipeline throughput from test-harness signing
            signed_jobs = []
            while True:
                item = sched.dequeue()
                if item is None:
                    break
                t, (pref, idx0) = item
                signed_jobs.append((t, make_signed_batch(t, pref, batch_sz, idx0)))

            latencies: list[float] = []
            t_start = time.perf_counter()
            cpu_start = time.process_time()
            per_tenant_done = {t: 0 for t in tenants}
            duplicates_sent = 0
            duplicates_replayed = 0

            for i, (t, raw) in enumerate(signed_jobs):
                conn = writer_pool[i % len(writer_pool)]
                b0 = time.perf_counter()
                rec = await ingest_with_receipt(conn, t, "net", raw, metrics=metrics)
                latencies.append((time.perf_counter() - b0) * 1000.0)
                per_tenant_done[t] += rec["accepted"]
                # Every 10th batch, replay identical signed batch to verify idempotency under load
                if i % 10 == 0:
                    duplicates_sent += batch_sz
                    r_dup = await ingest_with_receipt(conn, t, "net", raw, metrics=metrics)
                    duplicates_replayed += r_dup["replayed"]
                # Pace to target rate if ahead of schedule
                if target_eps > 0:
                    expected_t = ((i + 1) * batch_sz) / target_eps
                    sleep_s = expected_t - (time.perf_counter() - t_start)
                    if sleep_s > 0.002:
                        await asyncio.sleep(sleep_s)

            # Run checkpoint replay + defensive analytics + correlation + RCA on t-alpha
            a0 = time.perf_counter()
            events_a, cur_a = await read_events_from_checkpoint(reader, "t-alpha", f"cons-{name}", until=now + timedelta(seconds=5), limit=5000)
            edges = [("api", "db")]
            an_res = analyze(events_a, "t-alpha", now + timedelta(seconds=5),
                             graph={"edges": edges, "expected_pin": graph_pin("t-alpha", edges)})
            # Simulate worker interruption BEFORE committing checkpoint -> replay must recover identically!
            events_retry, cur_retry = await read_events_from_checkpoint(reader, "t-alpha", f"cons-{name}", until=now + timedelta(seconds=5), limit=5000)
            assert len(events_retry) == len(events_a)
            if cur_retry is not None:
                await commit_checkpoint(reader, "t-alpha", f"cons-{name}", cur_retry)
            events_after, _ = await read_events_from_checkpoint(reader, "t-alpha", f"cons-{name}", until=now + timedelta(seconds=5), limit=5000)
            assert len(events_after) == 0
            analysis_ms = (time.perf_counter() - a0) * 1000.0

            elapsed = time.perf_counter() - t_start
            cpu_elapsed = time.process_time() - cpu_start
            slats = sorted(latencies)
            total_acc = sum(per_tenant_done.values())
            results[name] = {
                "target_eps": target_eps,
                "duration_s": round(elapsed, 3),
                "achieved_eps": round(total_acc / max(elapsed, 1e-6), 1),
                "total_accepted": total_acc,
                "duplicates_sent": duplicates_sent,
                "duplicates_safely_replayed": duplicates_replayed,
                "per_tenant_accepted": per_tenant_done,
                "batch_latency_ms": {
                    "p50": _pct(slats, 0.50),
                    "p95": _pct(slats, 0.95),
                    "p99": _pct(slats, 0.99),
                },
                "cpu_seconds": round(cpu_elapsed, 3),
                "checkpoint_recovery_verified": True,
                "analytics_and_rca_ms": round(analysis_ms, 2),
                "analytics_reports": len(an_res["reports"]),
                "incident_correlation_count": an_res["incident_correlation"]["incident_count"],
                "active_pg_connections": await owner.fetchval("SELECT count(*) FROM pg_stat_activity WHERE datname='postgres'"),
            }

        await run_paced("sustained_100_eps", 100, 3, 25)
        profiler.enable()
        await run_paced("sustained_1000_eps", 1000, 3, 100)

        # Run explicit 4,000-event unpaced burst cleanly (20 batches x 200)
        burst_jobs = [(tenants[b % 4], make_signed_batch(tenants[b % 4], f"burst-{b}", 200, b * 200)) for b in range(20)]
        b_lats = []
        b0 = time.perf_counter()
        acc_b = 0
        for idx, (t, raw) in enumerate(burst_jobs):
            t0 = time.perf_counter()
            r = await ingest_with_receipt(writer_pool[idx % 4], t, "net", raw)
            b_lats.append((time.perf_counter() - t0) * 1000.0)
            acc_b += r["accepted"]
        b_el = time.perf_counter() - b0
        profiler.disable()
        b_lats.sort()
        results["peak_burst_4000_events"] = {
            "target_eps": "unpaced",
            "duration_s": round(b_el, 3),
            "achieved_eps": round(acc_b / max(b_el, 1e-6), 1),
            "total_accepted": acc_b,
            "batch_latency_ms": {"p50": _pct(b_lats, 0.50), "p95": _pct(b_lats, 0.95), "p99": _pct(b_lats, 0.99)},
        }

        db_size_after = await owner.fetchval("SELECT pg_database_size('postgres')")
        total_rows = await owner.fetchval("SELECT count(*) FROM titan_ingest.event")
        _, peak_mem = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        s_io = io.StringIO()
        ps = pstats.Stats(profiler, stream=s_io).sort_stats("cumulative")
        ps.print_stats(10)

        return {
            "schema_version": "titan-sustained-performance/v1",
            "environment": {
                "os": platform.platform(),
                "python": platform.python_version(),
                "cpu_count": os.cpu_count(),
                "database": "Native PostgreSQL 16 (disposable local cluster)",
            },
            "storage": {
                "total_events_stored": int(total_rows),
                "pg_bytes_before": int(db_size_before),
                "pg_bytes_after": int(db_size_after),
                "pg_growth_mb": round((db_size_after - db_size_before) / (1024 * 1024), 3),
                "bytes_per_event_with_indexes": round((db_size_after - db_size_before) / max(1, total_rows), 1),
            },
            "python_peak_traced_ram_mb": round(peak_mem / (1024 * 1024), 2),
            "workloads": results,
            "cprofile_top10_cumulative": s_io.getvalue().splitlines()[:18],
            "limitations": [
                "Single-node local disposable PostgreSQL 16 measurement; does not prove multi-host horizontal scalability.",
                "Pre-signed batches isolate server verification + persistence + analytics cost from exporter signing.",
            ],
        }
    finally:
        for conn in (*writer_pool, reader, owner):
            await conn.close(timeout=3)


def main() -> None:
    initdb = _pg_bin("initdb")
    pg_ctl = _pg_bin("pg_ctl")
    with tempfile.TemporaryDirectory(dir="/tmp" if os.name == "posix" else None, ignore_cleanup_errors=True) as host:
        db = str(Path(host) / "pg")
        subprocess.run([initdb, "-D", db, "-U", "lab", "-A", "trust", "--locale=C", "-E", "UTF8"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
            report = asyncio.run(_run_workload(target_host, target_port))
        finally:
            subprocess.run([pg_ctl, "-D", db, "-m", "fast", "stop"],
                           check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for name, w in report["workloads"].items():
        print(f"[{name}] achieved_eps={w['achieved_eps']} accepted={w['total_accepted']} p50={w['batch_latency_ms']['p50']}ms p99={w['batch_latency_ms']['p99']}ms")
    print(f"Storage growth: {report['storage']['pg_growth_mb']} MB for {report['storage']['total_events_stored']} events; Peak Python RAM: {report['python_peak_traced_ram_mb']} MB")


if __name__ == "__main__":
    main()
