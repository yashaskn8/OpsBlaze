"""Single-machine Windows-native backend load and fault-injection lab (Objective 3).

Runs strictly against an isolated, disposable loopback PostgreSQL cluster created
via `tests.native_cluster.migrated_cluster()`. Never touches developer databases,
external hosts, or production infrastructure.

Honesty scope: measures local single-process ASGI + single-host PostgreSQL capacity
(NOT distributed multi-node enterprise cluster deployment).
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import secrets
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from tests.native_cluster import isolated_database, migrated_cluster


def _peak_working_set_mb() -> float | None:
    if os.name != "nt":
        return None
    try:
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        k32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return round(counters.PeakWorkingSetSize / (1024 * 1024), 2)
    except Exception:
        return None
    return None


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return round(s[idx], 2)


async def _run_concurrent_workload(
    client: httpx.AsyncClient,
    concurrency: int,
    total_requests: int,
    fn,
) -> dict[str, Any]:
    sem = asyncio.Semaphore(concurrency)
    lat_ms: list[float] = []
    statuses: Counter[str] = Counter()

    async def _one(i: int):
        async with sem:
            t0 = time.perf_counter()
            try:
                resp = await fn(client, i)
                code_tag = str(resp.status_code)
                if resp.status_code == 503:
                    try:
                        err_code = resp.json().get("code")
                        if err_code:
                            code_tag = f"503:{err_code}"
                    except Exception:
                        pass
                statuses[code_tag] += 1
                lat_ms.append((time.perf_counter() - t0) * 1000.0)
                return resp
            except Exception as exc:
                statuses[f"EXC:{type(exc).__name__}"] += 1
                lat_ms.append((time.perf_counter() - t0) * 1000.0)
                return None

    t_cpu0 = time.process_time()
    t0 = time.perf_counter()
    resps = await asyncio.gather(*(_one(i) for i in range(total_requests)))
    wall_s = time.perf_counter() - t0
    cpu_s = time.process_time() - t_cpu0
    return {
        "concurrency": concurrency,
        "requests": total_requests,
        "wall_s": round(wall_s, 3),
        "cpu_s": round(cpu_s, 3),
        "rps": round(total_requests / max(wall_s, 1e-6), 2),
        "p50_ms": _pct(lat_ms, 0.50),
        "p95_ms": _pct(lat_ms, 0.95),
        "p99_ms": _pct(lat_ms, 0.99),
        "statuses": dict(sorted(statuses.items())),
        "peak_rss_mb": _peak_working_set_mb(),
        "_resps": resps,
    }


async def _bench_collector_remember() -> dict[str, Any]:
    from backend.live_collector import CollectorState

    st = CollectorState()
    n = 10000
    t0 = time.perf_counter()
    for i in range(n):
        st.remember(f"evt-{i:06d}")
    # Also probe duplicate hits at full cache size (8192)
    t1 = time.perf_counter()
    hits = sum(1 for i in range(2000) if not st.remember(f"evt-{9999 - i:06d}"))
    t2 = time.perf_counter()
    return {
        "inserts": n,
        "insert_ms": round((t1 - t0) * 1000.0, 2),
        "dup_probes_at_full_cache": 2000,
        "dup_hits": hits,
        "dup_probe_ms": round((t2 - t1) * 1000.0, 2),
    }


async def _run_suite(db_url: str) -> dict[str, Any]:
    token = secrets.token_hex(24)
    rev_token = secrets.token_hex(24)
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    os.environ["OPSBLAZE_ENVIRONMENT"] = "development"
    os.environ["OPSBLAZE_LOCAL_TOKEN"] = token
    os.environ["OPSBLAZE_REVIEW_TOKEN"] = rev_token
    os.environ["OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE"] = "5000"
    os.environ["OPSBLAZE_MAX_ACTIVE_INCIDENTS_PER_TENANT"] = "2000"
    os.environ["OPSBLAZE_MAX_ACTIVE_INCIDENTS_GLOBAL"] = "5000"

    from backend import api as api_mod
    from backend.database import close_database, get_engine, get_session_maker
    from backend.models import Incident, OutboxEntry
    from backend.settings import get_settings
    from backend.workers.outbox import acknowledge_claim, acknowledge_claims, claim_intent_batch

    get_settings.cache_clear()
    await close_database()
    sessions = get_session_maker()
    created_ids: list[tuple[str, str]] = []
    tiers: list[dict[str, Any]] = []

    transport = httpx.ASGITransport(app=api_mod.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://opsblaze.local") as client:
        # Warmup
        w = await client.get("/healthz")
        assert w.status_code == 200

        # 1. Progressive concurrency: admission writes (POST /v1/incidents)
        for conc in (1, 8, 32, 64):
            total = 64 if conc <= 32 else 128
            async def _post_inc(cli, i, _c=conc):
                tenant = f"load-{_c}-{i % 8}"
                key = f"adm-{_c}-{i}"
                return await cli.post(
                    "/v1/incidents",
                    headers={"X-Tenant-Id": tenant, "X-OpsBlaze-Token": token, "Idempotency-Key": key},
                    json={"target_id": f"svc-{i % 16}"},
                )

            res = await _run_concurrent_workload(client, conc, total, _post_inc)
            for idx, r in enumerate(res.pop("_resps")):
                if r is not None and r.status_code == 202:
                    created_ids.append((f"load-{conc}-{idx % 8}", r.json()["id"]))
            res["workload"] = "post_incidents_unique"
            tiers.append(res)

        # 2. Idempotent replay burst (64 concurrent identical requests -> 1 row)
        async def _post_dup(cli, _i):
            return await cli.post(
                "/v1/incidents",
                headers={"X-Tenant-Id": "load-idem", "X-OpsBlaze-Token": token, "Idempotency-Key": "shared-key-1"},
                json={"target_id": "svc-idem"},
            )

        idem_res = await _run_concurrent_workload(client, 32, 64, _post_dup)
        idem_ids = {r.json()["id"] for r in idem_res.pop("_resps") if r is not None and r.status_code == 202}
        idem_res["workload"] = "post_incidents_idempotent_replay"
        idem_res["distinct_incident_ids"] = len(idem_ids)
        tiers.append(idem_res)

        # 3. Progressive concurrency: reads (GET /v1/incidents/{id})
        sample_tenant, sample_id = created_ids[0]
        for conc in (1, 16, 64):
            async def _get_inc(cli, _i):
                return await cli.get(
                    f"/v1/incidents/{sample_id}",
                    headers={"X-Tenant-Id": sample_tenant, "X-OpsBlaze-Token": token},
                )

            rres = await _run_concurrent_workload(client, conc, 128, _get_inc)
            rres.pop("_resps")
            rres["workload"] = "get_incident"
            tiers.append(rres)

        # 4. Outbox concurrent draining across 4 workers (verify zero loss, zero duplicate acks)
        async with sessions() as s:
            expected_inc_count = int(await s.scalar(select(func.count(Incident.id))))
            expected_outbox = int(await s.scalar(select(func.count(OutboxEntry.id)).where(OutboxEntry.delivered_at.is_(None))))

        claimed_ids: list[int] = []
        ack_total = 0
        claim_lock = asyncio.Lock()
        t_ob0 = time.perf_counter()

        async def _worker():
            nonlocal ack_total
            while True:
                batch = await claim_intent_batch(sessions, domain="temporal", limit=20)
                if not batch:
                    break
                acked = await acknowledge_claims(sessions, batch)
                async with claim_lock:
                    claimed_ids.extend(c[0] for c in batch)
                    ack_total += acked

        await asyncio.gather(*(_worker() for _ in range(4)))
        ob_wall_s = time.perf_counter() - t_ob0
        async with sessions() as s:
            remaining = int(await s.scalar(select(func.count(OutboxEntry.id)).where(OutboxEntry.delivered_at.is_(None))))
        outbox_report = {
            "workers": 4,
            "expected_incidents": expected_inc_count,
            "expected_outbox_entries": expected_outbox,
            "claimed_total": len(claimed_ids),
            "unique_claimed": len(set(claimed_ids)),
            "duplicate_claims": len(claimed_ids) - len(set(claimed_ids)),
            "acknowledged_total": ack_total,
            "remaining_undelivered": remaining,
            "drain_wall_s": round(ob_wall_s, 3),
            "drain_eps": round(ack_total / max(ob_wall_s, 1e-6), 2),
        }

        # 5. Fault-injection checks
        faults: dict[str, Any] = {}
        # 5a. Oversized body -> 413
        big = b'{"target_id":"' + b"a" * (2 * 1024 * 1024) + b'"}'
        r413 = await client.post(
            "/v1/incidents",
            headers={"X-Tenant-Id": "fi", "X-OpsBlaze-Token": token, "Idempotency-Key": "fi-413", "Content-Type": "application/json"},
            content=big,
        )
        faults["oversized_body_status"] = r413.status_code

        # 5b. Idempotency conflict -> 409
        r409 = await client.post(
            "/v1/incidents",
            headers={"X-Tenant-Id": "load-idem", "X-OpsBlaze-Token": token, "Idempotency-Key": "shared-key-1"},
            json={"target_id": "DIFFERENT-TARGET"},
        )
        faults["idempotency_conflict_status"] = r409.status_code

        # 5c. Malformed JSON -> 422
        r422 = await client.post(
            "/v1/incidents",
            headers={"X-Tenant-Id": "fi", "X-OpsBlaze-Token": token, "Idempotency-Key": "fi-422", "Content-Type": "application/json"},
            content=b"{not-json",
        )
        faults["malformed_json_status"] = r422.status_code

        # 5d. Cross-tenant GET isolation -> 404
        r404 = await client.get(
            f"/v1/incidents/{sample_id}",
            headers={"X-Tenant-Id": "other-tenant", "X-OpsBlaze-Token": token},
        )
        faults["cross_tenant_get_status"] = r404.status_code

        # 5e. Simulated DB failure rollback -> 503 and zero persisted row
        orig_admit = api_mod.admit_incident

        async def _boom(*args, **kwargs):
            raise OperationalError("SELECT 1", {}, RuntimeError("simulated db outage"))

        api_mod.admit_incident = _boom
        try:
            r503 = await client.post(
                "/v1/incidents",
                headers={"X-Tenant-Id": "fi-db", "X-OpsBlaze-Token": token, "Idempotency-Key": "fi-503"},
                json={"target_id": "svc-db-fail"},
            )
        finally:
            api_mod.admit_incident = orig_admit
        async with sessions() as s:
            fi_rows = int(await s.scalar(select(func.count(Incident.id)).where(Incident.tenant_id == "fi-db")))
        faults["db_outage_status"] = r503.status_code
        faults["db_outage_persisted_rows"] = fi_rows
        faults["db_outage_leaks_dsn"] = "postgresql" in r503.text.lower() or "select 1" in r503.text.lower()

        # 5f. Rate-limit enforcement under default-like limit (limit=5/min)
        os.environ["OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE"] = "5"
        get_settings.cache_clear()
        rl_statuses = []
        for i in range(8):
            rr = await client.post(
                "/v1/incidents",
                headers={"X-Tenant-Id": "fi-rl", "X-OpsBlaze-Token": token, "Idempotency-Key": f"rl-{i}"},
                json={"target_id": f"svc-rl-{i}"},
            )
            rl_statuses.append(rr.status_code)
        faults["rate_limit_statuses_limit5"] = rl_statuses

        # 5g. Stale outbox claim ack rejection on an *undelivered* row from 5f
        async with sessions() as s:
            undeliv = await s.scalar(select(OutboxEntry).where(OutboxEntry.delivered_at.is_(None)).limit(1))
            if undeliv is not None:
                inc_row = await s.get(Incident, undeliv.incident_id)
                stale_claim = (undeliv.id, inc_row.tenant_id, str(undeliv.incident_id), undeliv.kind, undeliv.payload, undeliv.attempt + 99)
                faults["stale_outbox_ack_on_undelivered_accepted"] = await acknowledge_claim(sessions, stale_claim)
            else:
                faults["stale_outbox_ack_on_undelivered_accepted"] = None

    eng = get_engine()
    pool_info = {"pool_size": eng.pool.size(), "overflow": eng.pool.overflow()}
    await close_database()
    get_settings.cache_clear()

    return {
        "scope": "SINGLE_MACHINE_WINDOWS_NATIVE_LOOPBACK_PG_NOT_DISTRIBUTED_CLUSTER",
        "cpu_count": os.cpu_count(),
        "pool_config": pool_info,
        "peak_rss_mb": _peak_working_set_mb(),
        "workloads": tiers,
        "outbox_concurrency": outbox_report,
        "fault_injection": faults,
        "live_collector_remember_bench": await _bench_collector_remember(),
    }


def main() -> None:
    with migrated_cluster() as env:
        with isolated_database(env) as db_env:
            res = asyncio.run(_run_suite(db_env["OPSBLAZE_DATABASE_URL"]))
    dest = Path("docs/engineering/titan_enterprise_ascension/load_lab_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
