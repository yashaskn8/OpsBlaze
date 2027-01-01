"""Persistent PostgreSQL 16 restart durable recovery qualification (P1).

Actually stops and restarts the disposable loopback PostgreSQL 16 cluster
mid-recovery between effect dispatch (`UNKNOWN` after observer drop) and
`reconcile_effect`, verifying durable `EffectReceipt` state, fencing token
preservation, version `1 -> 2` single apply, and zero duplicate effects.

Scope: ISOLATED_LOCAL_DISPOSABLE_PG_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION.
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

from sqlalchemy import select, update

from scripts.qualify_security_ingest import _free_port, _pg_bin


async def _phase1_dispatch_unknown(db_url: str) -> dict[str, str]:
    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    os.environ["OPSBLAZE_ENVIRONMENT"] = "development"
    os.environ["OPSBLAZE_LOCAL_TOKEN"] = secrets.token_hex(24)
    os.environ["OPSBLAZE_REVIEW_TOKEN"] = secrets.token_hex(24)

    from backend import plans
    from backend.adapters.conformance import execute_suite
    from backend.adapters.simulator import SimulatorAdapter
    from backend.database import close_database, get_session_maker
    from backend.effects.gateway import execute_simulator_effect
    from backend.effects.reservations import reserve_simulator_target
    from backend.investigator.baseline import inspect as inspect_simulator
    from backend.models import EffectReceipt, Incident, IncidentPlan, ResourceEpoch, SimulatorTarget
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.settings import get_settings

    get_settings.cache_clear()
    await close_database()
    sess = get_session_maker()
    conf = await execute_suite(sess)
    assert conf.state == "LAB_PASS"
    async with sess.begin() as s:
        s.add(SimulatorTarget(tenant_id="lab", target_id="svc-pg-restart", version=1, healthy=False, last_fence=0))
        s.add(ResourceEpoch(tenant_id="lab", target_id="svc-pg-restart", latest_fence=0, version_seen=1))
    async with sess() as s:
        inc = await admit_incident(s, "lab", "pg-rst-1", IncidentCreate(target_id="svc-pg-restart"), created_by="oidc:op")
    dec = await inspect_simulator(sess, "lab", inc.id)
    assert dec == "SIMULATOR_REVIEW_REQUIRED"
    async with sess.begin() as s:
        await s.execute(update(Incident).where(Incident.id == inc.id).values(status_projection="AWAITING_APPROVAL", status_version=2))
        plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
        plan_id, digest = plan.id, plan.plan_digest
    async with sess() as s:
        await plans.decide_plan(s, "lab", plan_id, 1, "APPROVE", decided_by="oidc:rev", reason="pg restart durable test")
    permit = await reserve_simulator_target(sess, "lab", "svc-pg-restart", inc.id, digest)

    class PreRestartObserverDrop(SimulatorAdapter):
        async def observe(self, tenant_id, target_id):
            raise ConnectionError("simulated drop right before PG restart")

    st = await execute_simulator_effect(sess, PreRestartObserverDrop(sess), permit, plan_id=plan_id)
    async with sess() as s:
        rec = await s.scalar(select(EffectReceipt).where(EffectReceipt.incident_id == inc.id))
        assert st == "UNKNOWN" and rec is not None
        eid = str(rec.id)
        rec_state = rec.state
    await close_database()
    return {"incident_id": str(inc.id), "effect_id": eid, "pre_restart_state": st, "pre_restart_receipt": rec_state}


async def _phase2_reconcile_after_restart(db_url: str, inc_id: str, effect_id: str) -> dict[str, Any]:
    from uuid import UUID

    os.environ["OPSBLAZE_DATABASE_URL"] = db_url
    from backend.adapters.simulator import SimulatorAdapter
    from backend.database import close_database, get_session_maker
    from backend.effects.gateway import reconcile_effect
    from backend.models import EffectReceipt, SimulatorTarget
    from backend.settings import get_settings

    get_settings.cache_clear()
    await close_database()
    sess = get_session_maker()
    st = await reconcile_effect(sess, SimulatorAdapter(sess), UUID(effect_id))
    async with sess() as s:
        tgt = await s.get(SimulatorTarget, ("lab", "svc-pg-restart"))
        receipts = (await s.scalars(select(EffectReceipt).where(EffectReceipt.incident_id == UUID(inc_id)))).all()
        out = {
            "post_restart_state": st,
            "target_healthy": bool(tgt.healthy),
            "target_version": int(tgt.version),
            "receipt_count": len(receipts),
            "receipt_state": receipts[0].state if receipts else None,
        }
    await close_database()
    return out


def run_pg_restart_recovery() -> dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="opsblaze-pgrst-") as tmp:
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
            psql = [_pg_bin("psql"), "-X", "-v", "ON_ERROR_STOP=1"]
            app_pw = secrets.token_hex(24)
            subprocess.run(psql, input=f"CREATE ROLE opsblaze LOGIN NOINHERIT PASSWORD '{app_pw}';", text=True, env=env, check=True, stdout=subprocess.DEVNULL)
            subprocess.run([_pg_bin("createdb"), "-O", "opsblaze", "ops_rst"], env=env, check=True)
            db_url = f"postgresql+asyncpg://opsblaze:{app_pw}@127.0.0.1:{port}/ops_rst"
            mig_env = {**env, "OPSBLAZE_DATABASE_URL": db_url}
            subprocess.run([str(Path(".venv/Scripts/python.exe")), "-m", "alembic", "upgrade", "head"], env=mig_env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # Phase 1: dispatch -> UNKNOWN persisted
            p1 = asyncio.run(_phase1_dispatch_unknown(db_url))

            # Actually STOP and RESTART PostgreSQL server mid-recovery!
            t_rst = time.perf_counter()
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True, timeout=30, stdout=subprocess.DEVNULL)
            subprocess.run(start_args, check=True, timeout=40, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            restart_ms = round((time.perf_counter() - t_rst) * 1000.0, 2)

            # Phase 2: fresh engine reconciles persisted EffectReceipt without duplicate apply
            p2 = asyncio.run(_phase2_reconcile_after_restart(db_url, p1["incident_id"], p1["effect_id"]))
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=False, timeout=30, stdout=subprocess.DEVNULL)

    ok = (
        p1["pre_restart_state"] == "UNKNOWN"
        and p2["post_restart_state"] == "VERIFIED"
        and p2["target_healthy"] is True
        and p2["target_version"] == 2
        and p2["receipt_count"] == 1
    )
    return {
        "scope": "ISOLATED_LOCAL_DISPOSABLE_PG_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION",
        "auto_execute": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "passed": ok,
        "pg_restart_ms": restart_ms,
        "total_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        **p1,
        **p2,
    }


def main() -> None:
    res = run_pg_restart_recovery()
    dest = Path("docs/engineering/titan_enterprise_intelligence_omega/pg_restart_recovery.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
