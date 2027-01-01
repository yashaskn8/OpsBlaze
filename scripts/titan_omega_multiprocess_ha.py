"""Single-host multi-process local HA qualification against isolated PG16 (P1).

Spawns **2 independent OS Python admission processes** and **2 independent OS
outbox drain processes** against the SAME isolated loopback PostgreSQL 16 database.
Verifies:
1. Cross-process global active-incident cap (`max_active_incidents_global=40`) is
   NEVER breached even under simultaneous multi-process burst (80 unique attempts).
2. Cross-process idempotency (`tenant-idem` / `shared-mp-key`) yields exactly 1 row.
3. Cross-process outbox draining yields 0 duplicate claims and 0 lost intents.
4. Tenant fairness: noisy tenant capped at `max_active_incidents_per_tenant=25`
   never blocks other tenants until global cap is hit.

Scope honesty: SINGLE_HOST_MULTI_PROCESS_LOOPBACK_PG_NOT_MULTI_NODE_HA.
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
import secrets
import time
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from tests.native_cluster import isolated_database, migrated_cluster


def _admit_worker(db_url: str, token: str, proc_id: int, queue: Any) -> None:
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    os.environ["OPSBLAZE_ENVIRONMENT"] = "development"
    os.environ["OPSBLAZE_LOCAL_TOKEN"] = token
    os.environ["OPSBLAZE_REVIEW_TOKEN"] = secrets.token_hex(24)
    os.environ["OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE"] = "500"
    os.environ["OPSBLAZE_MAX_ACTIVE_INCIDENTS_PER_TENANT"] = "25"
    os.environ["OPSBLAZE_MAX_ACTIVE_INCIDENTS_GLOBAL"] = "40"

    async def _run() -> dict[str, Any]:
        import httpx

        from backend import api as api_mod
        from backend.database import close_database
        from backend.settings import get_settings

        get_settings.cache_clear()
        await close_database()
        t0 = time.perf_counter()
        ok = 0
        rl = 0
        errs = 0
        other_codes: dict[str, int] = {}
        idem_ids: set[str] = set()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_mod.app), base_url="http://opsblaze.local") as c:
            # 1. Cross-process idempotency race (8 requests per proc sharing same key!)
            async def _idem():
                return await c.post(
                    "/v1/incidents",
                    headers={"X-Tenant-Id": "mp-idem", "X-OpsBlaze-Token": token, "Idempotency-Key": "shared-mp-key"},
                    json={"target_id": "svc-shared"},
                )

            for r in await asyncio.gather(*(_idem() for _ in range(8))):
                if r.status_code == 202:
                    idem_ids.add(r.json()["id"])

            # 2. Cross-process global cap burst (40 unique requests per proc = 80 total vs cap 40!)
            async def _burst(i: int):
                tenant = "noisy" if i < 20 else f"t-{proc_id}-{i % 4}"
                return await c.post(
                    "/v1/incidents",
                    headers={"X-Tenant-Id": tenant, "X-OpsBlaze-Token": token, "Idempotency-Key": f"p{proc_id}-{i}"},
                    json={"target_id": f"svc-{i % 10}"},
                )

            for r in await asyncio.gather(*(_burst(i) for i in range(40))):
                if r.status_code == 202:
                    ok += 1
                elif r.status_code == 429:
                    rl += 1
                else:
                    errs += 1
                    tag = str(r.status_code)
                    if r.status_code == 503:
                        try:
                            code = r.json().get("code")
                            if code:
                                tag = f"503:{code}"
                        except Exception:
                            pass
                    other_codes[tag] = other_codes.get(tag, 0) + 1
        await close_database()
        return {"proc_id": proc_id, "ok": ok, "rate_limited_429": rl, "other_errors": errs, "other_codes": other_codes, "idem_ids": sorted(idem_ids), "wall_s": round(time.perf_counter() - t0, 3)}

    queue.put(asyncio.run(_run()))


def _outbox_worker(db_url: str, proc_id: int, queue: Any) -> None:
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url

    async def _drain() -> dict[str, Any]:
        from backend.database import close_database, get_session_maker
        from backend.settings import get_settings
        from backend.workers.outbox import acknowledge_claims, claim_intent_batch

        get_settings.cache_clear()
        await close_database()
        sessions = get_session_maker()
        claimed: list[int] = []
        acked = 0
        while True:
            batch = await claim_intent_batch(sessions, domain="temporal", limit=10)
            if not batch:
                break
            acked += await acknowledge_claims(sessions, batch)
            claimed.extend(c[0] for c in batch)
        await close_database()
        return {"proc_id": proc_id, "claimed": claimed, "acked": acked}

    queue.put(asyncio.run(_drain()))


async def _verify_db(db_url: str) -> dict[str, int]:
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    from backend.database import close_database, get_session_maker
    from backend.models import Incident, OutboxEntry
    from backend.settings import get_settings

    get_settings.cache_clear()
    await close_database()
    sessions = get_session_maker()
    async with sessions() as s:
        total_inc = int(await s.scalar(select(func.count(Incident.id))))
        noisy_inc = int(await s.scalar(select(func.count(Incident.id)).where(Incident.tenant_id == "noisy")))
        idem_inc = int(await s.scalar(select(func.count(Incident.id)).where(Incident.tenant_id == "mp-idem")))
        undeliv = int(await s.scalar(select(func.count(OutboxEntry.id)).where(OutboxEntry.delivered_at.is_(None))))
        total_ob = int(await s.scalar(select(func.count(OutboxEntry.id))))
    await close_database()
    return {"total_incidents": total_inc, "noisy_incidents": noisy_inc, "idem_incidents": idem_inc, "total_outbox": total_ob, "undelivered": undeliv}


def run_multiprocess_ha() -> dict[str, Any]:
    ctx = mp.get_context("spawn")
    token = secrets.token_hex(24)
    with migrated_cluster() as env:
        with isolated_database(env) as db_env:
            db_url = db_env["OPSBLAZE_DATABASE_URL"]
            t0 = time.perf_counter()
            q = ctx.Queue()
            procs = [ctx.Process(target=_admit_worker, args=(db_url, token, i, q)) for i in range(2)]
            for p in procs:
                p.start()
            admit_res = [q.get(timeout=45) for _ in procs]
            for p in procs:
                p.join(timeout=10)
            all_idem = {x for r in admit_res for x in r["idem_ids"]}

            # 2 independent OS outbox drainer processes
            qo = ctx.Queue()
            oprocs = [ctx.Process(target=_outbox_worker, args=(db_url, i, qo)) for i in range(2)]
            for p in oprocs:
                p.start()
            ob_res = [qo.get(timeout=45) for _ in oprocs]
            for p in oprocs:
                p.join(timeout=10)
            all_claimed = [cid for r in ob_res for cid in r["claimed"]]
            total_acked = sum(r["acked"] for r in ob_res)
            db_state = asyncio.run(_verify_db(db_url))
            wall_s = round(time.perf_counter() - t0, 3)

    return {
        "scope": "SINGLE_HOST_MULTI_PROCESS_LOOPBACK_PG_NOT_MULTI_NODE_HA",
        "admit_processes": 2,
        "outbox_processes": 2,
        "wall_s": wall_s,
        "global_cap_configured": 40,
        "tenant_cap_configured": 25,
        "global_cap_respected": db_state["total_incidents"] <= 40,
        "tenant_cap_respected": db_state["noisy_incidents"] <= 25,
        "cross_process_idempotency_unique_ids": len(all_idem),
        "other_errors": sum(r["other_errors"] for r in admit_res),
        "outbox_claimed_total": len(all_claimed),
        "outbox_unique_claimed": len(set(all_claimed)),
        "outbox_duplicates": len(all_claimed) - len(set(all_claimed)),
        "outbox_acked": total_acked,
        "db_state": db_state,
        "admit_workers": admit_res,
    }


def main() -> None:
    res = run_multiprocess_ha()
    dest = Path("docs/engineering/titan_enterprise_intelligence_omega/multiprocess_ha_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
