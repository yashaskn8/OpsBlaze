"""Titan Omega II: 3-rep matched PG16 load lab & escrowed-capacity stress check."""

from __future__ import annotations

import asyncio
import json
import math
import statistics
from pathlib import Path
from typing import Any

from scripts.titan_ascension_load_lab import _run_suite
from tests.native_cluster import isolated_database, migrated_cluster


def _summarize(reps: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    keys = [(w["workload"], w["concurrency"]) for w in reps[0]["workloads"]]
    for wl, conc in keys:
        rows = [w for r in reps for w in r["workloads"] if w["workload"] == wl and w["concurrency"] == conc]
        rps = [x["rps"] for x in rows]
        p95 = [x["p95_ms"] for x in rows]
        p50 = [x["p50_ms"] for x in rows]
        cpu = [x["cpu_s"] for x in rows]
        out[f"{wl}_c{conc}"] = {
            "rps_mean": round(statistics.mean(rps), 2),
            "rps_std": round(statistics.stdev(rps), 2) if len(rps) > 1 else 0.0,
            "p50_ms_mean": round(statistics.mean(p50), 2),
            "p95_ms_mean": round(statistics.mean(p95), 2),
            "p95_ms_std": round(statistics.stdev(p95), 2) if len(p95) > 1 else 0.0,
            "cpu_s_mean": round(statistics.mean(cpu), 3),
            "sample_statuses": rows[0]["statuses"],
            "peak_rss_mb": max(x.get("peak_rss_mb") or 0.0 for x in rows),
        }
    ob_eps = [r["outbox_concurrency"]["drain_eps"] for r in reps]
    out["outbox_4w_drain"] = {
        "eps_mean": round(statistics.mean(ob_eps), 2),
        "eps_std": round(statistics.stdev(ob_eps), 2) if len(ob_eps) > 1 else 0.0,
        "dup_total": sum(r["outbox_concurrency"]["duplicate_claims"] for r in reps),
        "undelivered_total": sum(r["outbox_concurrency"]["remaining_undelivered"] for r in reps),
    }
    return out


async def _adversarial_escrow_check(db_url: str) -> dict[str, Any]:
    """Verify exact global/tenant caps under shard skew, raw SQL updates, and limit changes."""
    import os
    import secrets

    from sqlalchemy import func, select, text, update

    from backend.database import close_database, get_session_maker
    from backend.models import AdmissionCapacityShard, Incident
    from backend.schemas import IncidentCreate
    from backend.services import RateLimited, admit_incident
    from backend.settings import Settings, get_settings

    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    get_settings.cache_clear()
    await close_database()
    sess = get_session_maker()

    s_tight = Settings(
        database_url=db_url,
        admission_limit_per_minute=500,
        max_active_incidents_per_tenant=10,
        max_active_incidents_global=13,  # non-multiple of 8!
    )
    admitted = 0
    rejected = 0
    async def _one(i: int):
        nonlocal admitted, rejected
        async with sess() as s:
            try:
                await admit_incident(s, f"esc-{i % 4}", f"ek-{i}-{secrets.token_hex(4)}", IncidentCreate(target_id="svc"), settings=s_tight)
                admitted += 1
            except RateLimited:
                rejected += 1

    await asyncio.gather(*(_one(i) for i in range(40)))
    async with sess() as s:
        active_1 = int(await s.scalar(select(func.count(Incident.id))))
        quota_sum = int(await s.scalar(select(func.sum(AdmissionCapacityShard.quota))))
        shard_sum = int(await s.scalar(select(func.sum(AdmissionCapacityShard.active_count))))

    # Raw SQL status transition freeing 5 incidents -> capacity MUST reopen immediately!
    async with sess.begin() as s:
        ids = (await s.scalars(select(Incident.id).limit(5))).all()
        await s.execute(update(Incident).where(Incident.id.in_(ids)).values(status_projection="NEEDS_REVIEW"))
    async with sess() as s:
        reopened = 0
        for i in range(10):
            try:
                await admit_incident(s, f"reopen-{i}", f"rk-{i}", IncidentCreate(target_id="svc"), settings=s_tight)
                reopened += 1
            except RateLimited:
                pass
        total_active_2 = int(await s.scalar(text("SELECT count(*) FROM incident WHERE status_projection IN ('DISPATCH_PENDING','INVESTIGATING','AWAITING_APPROVAL','CANCEL_REQUESTED','REVIEW_ACKNOWLEDGED')")))
        shard_sum_2 = int(await s.scalar(select(func.sum(AdmissionCapacityShard.active_count))))
    # Lower global_limit dynamically below active count -> must reject immediately.
    s_low = Settings(database_url=db_url, admission_limit_per_minute=500, max_active_incidents_per_tenant=10, max_active_incidents_global=5)
    low_blocked = False
    async with sess() as s_low_call:
        try:
            await admit_incident(s_low_call, "low-t", "lk-1", IncidentCreate(target_id="svc"), settings=s_low)
        except RateLimited:
            low_blocked = True

    await close_database()
    ok = (
        admitted == 13
        and active_1 == 13
        and shard_sum == 13
        and quota_sum == 13
        and reopened == 5
        and total_active_2 == 13
        and shard_sum_2 == 13
        and low_blocked
    )
    return {
        "passed": ok,
        "admitted_vs_cap13": admitted,
        "rejected": rejected,
        "quota_sum": quota_sum,
        "shard_sum_1": shard_sum,
        "reopened_after_raw_sql_5": reopened,
        "total_active_2": total_active_2,
        "shard_sum_2": shard_sum_2,
        "lowered_limit_blocked": low_blocked,
    }


def main() -> None:
    reps = []
    for r in range(3):
        with migrated_cluster() as env:
            with isolated_database(env) as db_env:
                rep = asyncio.run(_run_suite(db_env["OPSBLAZE_DATABASE_URL"]))
                reps.append(rep)
                w32 = next(w for w in rep["workloads"] if w["workload"] == "post_incidents_unique" and w["concurrency"] == 32)
                print(f"REP {r + 1}/3: c32={w32['rps']} rps p95={w32['p95_ms']} ms cpu={w32['cpu_s']}s | ob={rep['outbox_concurrency']['drain_eps']} eps", flush=True)
    with migrated_cluster() as env:
        with isolated_database(env) as db_env:
            esc = asyncio.run(_adversarial_escrow_check(db_env["OPSBLAZE_DATABASE_URL"]))
    print("ESCROW ADVERSARIAL CHECK:", json.dumps(esc))
    assert esc["passed"], f"escrow check failed: {esc}"

    out = {
        "scope": "SINGLE_MACHINE_WINDOWS_NATIVE_LOOPBACK_PG_3REP_MATCHED",
        "architecture": "0065_escrowed_8shard_capacity_buckets_single_roundtrip_cte",
        "summary": _summarize(reps),
        "adversarial_escrow_check": esc,
        "reps": reps,
        "fault_injection_all_ok": all(
            r["fault_injection"]["oversized_body_status"] == 413
            and r["fault_injection"]["idempotency_conflict_status"] == 409
            and r["fault_injection"]["malformed_json_status"] == 422
            and r["fault_injection"]["cross_tenant_get_status"] == 404
            and r["fault_injection"]["db_outage_status"] == 503
            and r["fault_injection"]["db_outage_persisted_rows"] == 0
            and not r["fault_injection"]["db_outage_leaks_dsn"]
            and r["fault_injection"]["rate_limit_statuses_limit5"] == [202, 202, 202, 202, 202, 429, 429, 429]
            and r["fault_injection"]["stale_outbox_ack_on_undelivered_accepted"] is False
            for r in reps
        ),
    }
    dest = Path("docs/engineering/titan_omega_ii/load_lab_omega2.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest}")
    print(json.dumps(out["summary"], indent=2))
    assert math.isfinite(out["summary"]["post_incidents_unique_c32"]["rps_mean"])


if __name__ == "__main__":
    main()
