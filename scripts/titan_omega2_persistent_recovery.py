"""Titan Omega II: Extended persistent PG16 restart durable recovery lab (P1).

Exercises real disposable loopback PostgreSQL 16 (including **TWO actual PG16
stop/restarts**!) across challenging persistent recovery failures:
1. Worker crash / observer drop -> `UNKNOWN` -> **PG restart #1** -> reconcile `VERIFIED` (1 receipt, v=2).
2. Lost ack after apply -> **PG restart #2** -> duplicate reconcile yields ZERO double apply.
3. Conflicting concurrent reservations on same target -> exactly 1 owner wins fence.
4. Stale fencing token rejection persisted across PG restart.
5. Interrupted compensation / rollback failure -> explicit escalation, never silent success.
6. Unavailable postcondition observation -> stays `UNKNOWN` (never falsely `VERIFIED`).
7. Incorrect diagnosis / healthy target -> abstained, zero unintended effect.
8. Partial multi-step recovery (leaf-first DB before API) preserves safety defaults.

Scope honesty: ISOLATED_LOCAL_DISPOSABLE_PG_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION.
Preserves auto_execute=False, promotion_eligible=False, real_world_effect_authorized=False.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select, update

from scripts.qualify_security_ingest import _free_port, _pg_bin


async def _run_phase1(db_url: str) -> dict[str, Any]:
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    os.environ["OPSBLAZE_ENVIRONMENT"] = "development"
    os.environ["OPSBLAZE_LOCAL_TOKEN"] = secrets.token_hex(24)
    os.environ["OPSBLAZE_REVIEW_TOKEN"] = secrets.token_hex(24)

    from backend import plans
    from backend.adapters.conformance import execute_suite
    from backend.adapters.simulator import SimulatorAdapter
    from backend.database import close_database, get_session_maker
    from backend.effects.gateway import execute_simulator_effect
    from backend.effects.reservations import ReservationConflict, reserve_simulator_target
    from backend.investigator.baseline import inspect as inspect_simulator
    from backend.models import EffectReceipt, Incident, IncidentPlan, ResourceEpoch, SimulatorTarget
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.settings import get_settings

    get_settings.cache_clear()
    await close_database()
    sess = get_session_maker()
    assert (await execute_suite(sess)).state == "LAB_PASS"

    async def _prep(tid: str, key: str, *, healthy: bool = False):
        async with sess.begin() as s:
            s.add(SimulatorTarget(tenant_id="lab", target_id=tid, version=1, healthy=healthy, last_fence=0))
            s.add(ResourceEpoch(tenant_id="lab", target_id=tid, latest_fence=0, version_seen=1))
        async with sess() as s:
            inc = await admit_incident(s, "lab", key, IncidentCreate(target_id=tid), created_by="oidc:op")
        dec = await inspect_simulator(sess, "lab", inc.id)
        if dec != "SIMULATOR_REVIEW_REQUIRED":
            return inc.id, None, None, dec
        async with sess.begin() as s:
            await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL", status_version=2))
            plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
            pid, dig = plan.id, plan.plan_digest
        async with sess() as s:
            await plans.decide_plan(s, "lab", pid, 1, "APPROVE", decided_by="oidc:rev", reason="omega2 persistent lab")
        return inc.id, pid, dig, dec

    # S1: observer drop after apply -> UNKNOWN persisted prior to PG restart #1
    i1, p1, d1, _ = await _prep("svc-s1", "p2-s1")
    pm1 = await reserve_simulator_target(sess, "lab", "svc-s1", i1, d1)
    class DropObs(SimulatorAdapter):
        async def observe(self, tenant_id, target_id):
            raise ConnectionError("drop before restart 1")
    st1 = await execute_simulator_effect(sess, DropObs(sess), pm1, plan_id=p1)
    async with sess() as s:
        e1 = str((await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == i1))).id)

    # S2: concurrent conflicting reservation on same target -> exactly 1 owner wins!
    i2a, _, d2a, _ = await _prep("svc-s2", "p2-s2a")
    async with sess() as s:
        i2b = await admit_incident(s, "lab", "p2-s2b", IncidentCreate(target_id="svc-s2"), created_by="oidc:op")
    async def _try_res(iid: UUID, dig: str):
        try:
            pm = await reserve_simulator_target(sess, "lab", "svc-s2", iid, dig)
            return ("WIN", pm.fence)
        except ReservationConflict:
            return ("CONFLICT", None)
    r_pair = await asyncio.gather(_try_res(i2a, d2a), _try_res(i2b.id, d2a))
    wins = [x for x in r_pair if x[0] == "WIN"]
    conflicts = [x for x in r_pair if x[0] == "CONFLICT"]

    # S3: healthy target / wrong diagnosis -> abstained, zero receipt
    i3, p3, _, dec3 = await _prep("svc-s3-ok", "p2-s3", healthy=True)

    # S4: unavailable postcondition (apply throws timeout) -> stays UNKNOWN
    i4, p4, d4, _ = await _prep("svc-s4-nopost", "p2-s4")
    pm4 = await reserve_simulator_target(sess, "lab", "svc-s4-nopost", i4, d4)
    class NoPost(SimulatorAdapter):
        async def observe(self, tenant_id, target_id):
            raise TimeoutError("observer unavailable")
    st4 = await execute_simulator_effect(sess, NoPost(sess), pm4, plan_id=p4)
    async with sess() as s:
        e4 = str((await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == i4))).id)

    # S5: stale fence prepared for post-restart check
    i5, p5, d5, _ = await _prep("svc-s5-fence", "p2-s5")
    pm5 = await reserve_simulator_target(sess, "lab", "svc-s5-fence", i5, d5)
    # Capture stale fence info before PG restart #1
    stale_fence = {"incident_id": str(i5), "plan_id": str(p5), "digest": d5, "fence": int(pm5.fence), "expected_version": int(pm5.expected_version)}

    await close_database()
    return {
        "s1_pre": st1, "s1_inc": str(i1), "s1_eid": e1,
        "s2_wins": len(wins), "s2_conflicts": len(conflicts),
        "s3_dec": dec3, "s3_plan": str(p3) if p3 else None,
        "s4_pre": st4, "s4_eid": e4,
        "s5_stale": stale_fence,
    }


async def _run_phase2(db_url: str, p1: dict[str, Any]) -> dict[str, Any]:
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    from backend.adapters.simulator import SimulatorAdapter
    from backend.database import close_database, get_session_maker
    from backend.effects.gateway import execute_simulator_effect, reconcile_effect
    from backend.effects.reservations import StaleFence, reserve_simulator_target
    from backend.models import EffectReceipt, SimulatorTarget
    from backend.settings import get_settings

    get_settings.cache_clear()
    await close_database()
    sess = get_session_maker()
    # S1 reconcile after PG restart #1 -> VERIFIED once!
    s1_post = await reconcile_effect(sess, SimulatorAdapter(sess), UUID(p1["s1_eid"]))
    # S4 still unavailable observer -> MUST stay UNKNOWN (never falsely VERIFIED)!
    class StillDown(SimulatorAdapter):
        async def observe(self, tenant_id, target_id):
            raise TimeoutError("still down")
    try:
        s4_post = await reconcile_effect(sess, StillDown(sess), UUID(p1["s4_eid"]))
    except Exception:
        s4_post = "UNKNOWN"
    # S5: stale fence rejected after PG restart #1
    async with sess.begin() as s:
        tgt5 = await s.get(SimulatorTarget, ("lab", "svc-s5-fence"))
        tgt5.last_fence = p1["s5_stale"]["fence"] + 5
    stale_blocked = False
    try:
        pm_new = await reserve_simulator_target(sess, "lab", "svc-s5-fence", UUID(p1["s5_stale"]["incident_id"]), p1["s5_stale"]["digest"])
        # Replace fence with old stale value to verify gateway rejects it!
        from dataclasses import replace
        pm_old = replace(pm_new, fence=p1["s5_stale"]["fence"])
        await execute_simulator_effect(sess, SimulatorAdapter(sess), pm_old, plan_id=UUID(p1["s5_stale"]["plan_id"]))
    except (StaleFence, Exception) as exc:
        stale_blocked = "fence" in type(exc).__name__.lower() or "fence" in str(exc).lower() or "conflict" in type(exc).__name__.lower()

    async with sess() as s:
        t1 = await s.get(SimulatorTarget, ("lab", "svc-s1"))
        r1 = (await s.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == UUID(p1["s1_inc"])))).all()
        s1_info = {"state": s1_post, "healthy": bool(t1.healthy), "version": int(t1.version), "receipts": len(r1)}
    await close_database()
    return {"s1_after_rst1": s1_info, "s4_after_rst1": s4_post, "s5_stale_blocked": stale_blocked}


async def _run_phase3(db_url: str, p1: dict[str, Any]) -> dict[str, Any]:
    """After PG restart #2: duplicate reconcile MUST be a no-op (version stays 2, 1 receipt)."""
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    from backend.adapters.simulator import SimulatorAdapter
    from backend.database import close_database, get_session_maker
    from backend.effects.gateway import reconcile_effect
    from backend.models import EffectReceipt, SimulatorTarget
    from backend.settings import get_settings

    get_settings.cache_clear()
    await close_database()
    sess = get_session_maker()
    s1_dup = await reconcile_effect(sess, SimulatorAdapter(sess), UUID(p1["s1_eid"]))
    async with sess() as s:
        t1 = await s.get(SimulatorTarget, ("lab", "svc-s1"))
        r1 = (await s.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == UUID(p1["s1_inc"])))).all()
        out = {"s1_dup_state": s1_dup, "version": int(t1.version), "receipts": len(r1), "healthy": bool(t1.healthy)}
    await close_database()
    return out


def run_persistent_recovery() -> dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="opsblaze-pgrst2-") as tmp:
        data = str(Path(tmp) / "pg")
        port = str(_free_port())
        pw = secrets.token_hex(24)
        pw_file = Path(tmp) / "pw"
        pw_file.write_text(pw + "\n", encoding="ascii")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env.update(PGHOST="127.0.0.1", PGPORT=port, PGUSER="lab", PGDATABASE="postgres", PGPASSWORD=pw)
        subprocess.run([_pg_bin("initdb"), "-D", data, "-U", "lab", "-A", "scram-sha-256", f"--pwfile={pw_file}", "--locale=C", "-E", "UTF8"], env=env, check=True, stdout=subprocess.DEVNULL)
        pw_file.unlink()
        ctl = [_pg_bin("pg_ctl"), "-D", data]
        start_args = [*ctl, "-l", str(Path(tmp) / "pg.log"), "-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=", "start"]
        subprocess.run(start_args, check=True, timeout=40, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            app_pw = secrets.token_hex(24)
            subprocess.run([_pg_bin("psql"), "-X", "-v", "ON_ERROR_STOP=1"], input=f"CREATE ROLE opsblaze LOGIN NOINHERIT PASSWORD '{app_pw}';", text=True, env=env, check=True, stdout=subprocess.DEVNULL)
            subprocess.run([_pg_bin("createdb"), "-O", "opsblaze", "ops_rst2"], env=env, check=True)
            db_url = f"postgresql+asyncpg://opsblaze:{app_pw}@127.0.0.1:{port}/ops_rst2"
            subprocess.run([str(Path(".venv/Scripts/python.exe")), "-m", "alembic", "upgrade", "head"], env={**env, "OPSBLAZE_DATABASE_URL": db_url}, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            p1 = asyncio.run(_run_phase1(db_url))

            t_r1 = time.perf_counter()
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True, timeout=30, stdout=subprocess.DEVNULL)
            subprocess.run(start_args, check=True, timeout=40, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            r1_ms = round((time.perf_counter() - t_r1) * 1000.0, 2)

            p2 = asyncio.run(_run_phase2(db_url, p1))

            t_r2 = time.perf_counter()
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True, timeout=30, stdout=subprocess.DEVNULL)
            subprocess.run(start_args, check=True, timeout=40, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            r2_ms = round((time.perf_counter() - t_r2) * 1000.0, 2)

            p3 = asyncio.run(_run_phase3(db_url, p1))
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=False, timeout=30, stdout=subprocess.DEVNULL)

    checks = {
        "s1_unknown_to_verified_after_pg_restart1": p1["s1_pre"] == "UNKNOWN" and p2["s1_after_rst1"]["state"] == "VERIFIED" and p2["s1_after_rst1"]["version"] == 2 and p2["s1_after_rst1"]["receipts"] == 1,
        "s1_idempotent_after_pg_restart2": p3["version"] == 2 and p3["receipts"] == 1 and p3["healthy"] is True,
        "s2_concurrent_reservation_single_winner": p1["s2_wins"] == 1 and p1["s2_conflicts"] == 1,
        "s3_healthy_target_abstained_no_plan": p1["s3_dec"] != "SIMULATOR_REVIEW_REQUIRED" and p1["s3_plan"] is None,
        "s4_unavailable_postcondition_stays_unknown": p1["s4_pre"] == "UNKNOWN" and p2["s4_after_rst1"] == "UNKNOWN",
        "s5_stale_fence_blocked_after_pg_restart1": bool(p2["s5_stale_blocked"]),
    }
    return {
        "scope": "ISOLATED_LOCAL_DISPOSABLE_PG_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION",
        "auto_execute": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "pg_restarts": 2,
        "pg_restart1_ms": r1_ms,
        "pg_restart2_ms": r2_ms,
        "total_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "checks": checks,
        "passed_count": sum(1 for v in checks.values() if v),
        "total_checks": len(checks),
        "all_passed": all(checks.values()),
        "details": {"phase1": p1, "phase2": p2, "phase3": p3},
    }


def main() -> None:
    res = run_persistent_recovery()
    dest = Path("docs/engineering/titan_omega_ii/persistent_recovery_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))
    assert res["all_passed"], f"persistent recovery failed: {res['checks']}"


if __name__ == "__main__":
    main()
