"""Phase 8 sustained native PostgreSQL 16 + Python backend performance benchmark.

Measures sustained ingestion + concurrent checkpointed analytics/RCA/correlation using
a real asyncpg connection pool with an explicit warm-up interval followed by a
10-second steady-state 1,000+ eps measurement window, plus a 100 eps paced profile
and an unpaced 4,000-event burst profile.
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
    ingest_concurrent_batches,
    ingest_with_receipt,
    read_events_from_checkpoint,
)
from backend.security_rca import graph_pin  # noqa: E402

OUT_JSON = ROOT / "docs/engineering/TITAN_SUSTAINED_PERFORMANCE.json"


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


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return round(sorted_vals[min(len(sorted_vals) - 1, max(0, int(q * len(sorted_vals)) - 1))], 3)


async def _run_workload(host: str, port: int | None) -> dict:
    kw_base = dict(host=host, database="postgres", timeout=10)
    if port is not None:
        kw_base["port"] = port

    owner = await asyncpg.connect(user="lab", **kw_base)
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

    writer_pool = await asyncpg.create_pool(user="exporter", min_size=4, max_size=6, **kw_base)
    reader = await asyncpg.connect(user="analyst", **kw_base)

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
        # Warm-up (excluded from steady-state measurements)
        warm_jobs = [(tenants[b % 4], "net", make_signed_batch(tenants[b % 4], f"warm-{b}", 50, b * 50)) for b in range(8)]
        await ingest_concurrent_batches(writer_pool, warm_jobs, max_concurrency=4)

        async def run_sustained(
            name: str,
            *,
            target_eps: int,
            duration_s: int,
            batch_sz: int,
            concurrency: int,
            run_concurrent_analytics: bool,
        ):
            metrics = IngestMetrics()
            sched = FairTenantScheduler(max_queue_per_tenant=512, max_total_queued=2048)
            total_target = target_eps * duration_s
            n_batches = total_target // batch_sz
            for b in range(n_batches):
                t = tenants[b % len(tenants)]
                sched.enqueue(t, (f"{name}-b{b}", b * batch_sz))

            signed_jobs: list[tuple[str, bytes]] = []
            while True:
                item = sched.dequeue()
                if item is None:
                    break
                t, (pref, idx0) = item
                signed_jobs.append((t, make_signed_batch(t, pref, batch_sz, idx0)))

            latencies: list[float] = []
            per_tenant_done = {t: 0 for t in tenants}
            duplicates_sent = 0
            duplicates_replayed = 0
            analytics_cycles = 0
            analytics_events_processed = 0
            analytics_latencies: list[float] = []
            stop_analytics = asyncio.Event()
            edges = [("api", "db")]
            g_pin = graph_pin("t-alpha", edges)

            async def _analytics_loop():
                nonlocal analytics_cycles, analytics_events_processed
                while not stop_analytics.is_set():
                    a0 = time.perf_counter()
                    evs, cur = await read_events_from_checkpoint(
                        reader, "t-alpha", f"cons-{name}", until=now + timedelta(seconds=5), limit=2000,
                    )
                    if evs and cur is not None:
                        analyze(evs, "t-alpha", now + timedelta(seconds=5), graph={"edges": edges, "expected_pin": g_pin})
                        await commit_checkpoint(reader, "t-alpha", f"cons-{name}", cur)
                        analytics_cycles += 1
                        analytics_events_processed += len(evs)
                        analytics_latencies.append((time.perf_counter() - a0) * 1000.0)
                    await asyncio.sleep(0.25)

            analytics_task = asyncio.create_task(_analytics_loop()) if run_concurrent_analytics else None
            sem = asyncio.Semaphore(concurrency)
            t_start = time.perf_counter()
            cpu_start = time.process_time()

            async def _send_one(idx: int, tenant: str, raw: bytes):
                nonlocal duplicates_sent, duplicates_replayed
                async with sem, writer_pool.acquire() as conn:
                    b0 = time.perf_counter()
                    rec = await ingest_with_receipt(conn, tenant, "net", raw, metrics=metrics)
                    latencies.append((time.perf_counter() - b0) * 1000.0)
                    per_tenant_done[tenant] += rec["accepted"]
                    if idx % 10 == 0:
                        duplicates_sent += batch_sz
                        r_dup = await ingest_with_receipt(conn, tenant, "net", raw, metrics=metrics)
                        duplicates_replayed += r_dup["replayed"]

            # Dispatch in waves paced cleanly to target_eps while saturating pool concurrency
            in_flight: set[asyncio.Task] = set()
            for i, (t, raw) in enumerate(signed_jobs):
                task = asyncio.create_task(_send_one(i, t, raw))
                in_flight.add(task)
                task.add_done_callback(in_flight.discard)
                if len(in_flight) >= concurrency * 2:
                    await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
                if target_eps > 0:
                    expected_t = ((i + 1) * batch_sz) / target_eps
                    sleep_s = expected_t - (time.perf_counter() - t_start)
                    if sleep_s > 0.002:
                        await asyncio.sleep(sleep_s)
            if in_flight:
                await asyncio.gather(*in_flight)

            ingest_elapsed = time.perf_counter() - t_start
            cpu_elapsed = time.process_time() - cpu_start

            if analytics_task is not None:
                stop_analytics.set()
                await analytics_task

            # Final drain + verify zero remaining uncheckpointed events + interrupt-replay invariant
            drain_evs, drain_cur = await read_events_from_checkpoint(
                reader, "t-alpha", f"cons-{name}", until=now + timedelta(seconds=5), limit=5000,
            )
            drain_retry, _ = await read_events_from_checkpoint(
                reader, "t-alpha", f"cons-{name}", until=now + timedelta(seconds=5), limit=5000,
            )
            assert len(drain_retry) == len(drain_evs)
            if drain_cur is not None:
                await commit_checkpoint(reader, "t-alpha", f"cons-{name}", drain_cur)
                analytics_events_processed += len(drain_evs)
            after_evs, _ = await read_events_from_checkpoint(
                reader, "t-alpha", f"cons-{name}", until=now + timedelta(seconds=5), limit=5000,
            )
            assert len(after_evs) == 0

            slats = sorted(latencies)
            total_acc = sum(per_tenant_done.values())
            assert total_acc == total_target
            results[name] = {
                "target_eps": target_eps,
                "measurement_window_s": round(ingest_elapsed, 3),
                "achieved_eps": round(total_acc / max(ingest_elapsed, 1e-6), 1),
                "total_accepted": total_acc,
                "silently_dropped_events": total_target - total_acc,
                "duplicates_sent": duplicates_sent,
                "duplicates_safely_replayed": duplicates_replayed,
                "per_tenant_accepted": per_tenant_done,
                "batch_latency_ms": {
                    "p50": _pct(slats, 0.50),
                    "p95": _pct(slats, 0.95),
                    "p99": _pct(slats, 0.99),
                },
                "cpu_seconds": round(cpu_elapsed, 3),
                "concurrent_analytics_cycles": analytics_cycles,
                "analytics_events_checkpointed": analytics_events_processed,
                "analytics_cycle_p50_ms": _pct(sorted(analytics_latencies), 0.50),
                "checkpoint_recovery_verified": True,
                "active_pg_connections": await owner.fetchval("SELECT count(*) FROM pg_stat_activity WHERE datname='postgres'"),
            }

        await run_sustained("sustained_100_eps_3s", target_eps=100, duration_s=3, batch_sz=25, concurrency=2, run_concurrent_analytics=True)
        profiler.enable()
        await run_sustained("sustained_1000_eps_10s_steady_state", target_eps=1000, duration_s=10, batch_sz=100, concurrency=4, run_concurrent_analytics=True)

        # Unpaced 4,000-event concurrent burst (20 batches x 200 across pool)
        burst_jobs = [(tenants[b % 4], "net", make_signed_batch(tenants[b % 4], f"burst-{b}", 200, b * 200)) for b in range(20)]
        b_lats: list[float] = []
        b0 = time.perf_counter()

        async def _burst_one(t: str, s: str, raw: bytes) -> int:
            async with writer_pool.acquire() as conn:
                t0 = time.perf_counter()
                r = await ingest_with_receipt(conn, t, s, raw)
                b_lats.append((time.perf_counter() - t0) * 1000.0)
                return r["accepted"]

        acc_list = await asyncio.gather(*(_burst_one(t, s, r) for t, s, r in burst_jobs))
        b_el = time.perf_counter() - b0
        profiler.disable()

        b_lats.sort()
        acc_b = sum(acc_list)
        results["peak_burst_4000_events"] = {
            "target_eps": "unpaced_concurrent",
            "measurement_window_s": round(b_el, 3),
            "achieved_eps": round(acc_b / max(b_el, 1e-6), 1),
            "total_accepted": acc_b,
            "batch_latency_ms": {
                "p50": _pct(b_lats, 0.50),
                "p95": _pct(b_lats, 0.95),
                "p99": _pct(b_lats, 0.99),
            },
        }

        _, peak_ram = tracemalloc.get_traced_memory()
        db_size_after = await owner.fetchval("SELECT pg_database_size('postgres')")
        total_rows = await owner.fetchval("SELECT count(*) FROM titan_ingest.event")

        sio = io.StringIO()
        ps = pstats.Stats(profiler, stream=sio).sort_stats("cumulative")
        ps.print_stats(10)
        profile_lines = sio.getvalue().splitlines()

        return {
            "schema_version": "titan-sustained-performance/v2",
            "environment": {
                "os": platform.platform(),
                "python": platform.python_version(),
                "cpu_count": os.cpu_count(),
                "database": "Native PostgreSQL 16 (disposable local cluster, asyncpg pool max_size=6)",
                "warmup_events_excluded": 400,
            },
            "storage": {
                "total_events_stored": int(total_rows),
                "pg_bytes_before": int(db_size_before),
                "pg_bytes_after": int(db_size_after),
                "pg_growth_mb": round((db_size_after - db_size_before) / (1024 * 1024), 3),
                "bytes_per_event_with_indexes": round((db_size_after - db_size_before) / max(1, total_rows), 1),
            },
            "python_peak_traced_ram_mb": round(peak_ram / (1024 * 1024), 2),
            "workloads": results,
            "cprofile_top10_cumulative": profile_lines,
            "limitations": [
                "Single-node local disposable PostgreSQL 16 measurement; does not certify multi-host horizontal scalability (G3 remains BLOCKED).",
                "Pre-signed batches isolate server Ed25519 verification, PostgreSQL persistence, and concurrent checkpointed analytics from external exporter signing.",
            ],
        }
    finally:
        tracemalloc.stop()
        await writer_pool.close()
        await reader.close(timeout=3)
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
            report = asyncio.run(_run_workload(target_host, target_port))
        finally:
            subprocess.run([pg_ctl, "-D", db, "-m", "fast", "stop"],
                           check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for k, v in report["workloads"].items():
        print(f"[{k}] achieved_eps={v['achieved_eps']} accepted={v['total_accepted']} p50={v['batch_latency_ms']['p50']}ms p99={v['batch_latency_ms']['p99']}ms")
    print(f"Storage growth: {report['storage']['pg_growth_mb']} MB for {report['storage']['total_events_stored']} events; Peak Python RAM: {report['python_peak_traced_ram_mb']} MB")


if __name__ == "__main__":
    main()
