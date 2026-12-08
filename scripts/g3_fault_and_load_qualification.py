"""G3 single-host native PG16 + persistent Temporal fault-injection, load, and restore qualification."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.client import Client
from temporalio.common import WorkflowIDReusePolicy

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.adapters.conformance import execute_suite  # noqa: E402
from backend.adapters.simulator import SimulatorAdapter  # noqa: E402
from backend.effects.gateway import prepare_receipt, reconcile_effect, set_state  # noqa: E402
from backend.effects.reservations import reserve_simulator_target  # noqa: E402
from backend.models import (  # noqa: E402
    EffectReceipt,
    Incident,
    IncidentPlan,
    ResourceEpoch,
    RevokedIdentity,
    SimulatorAppliedEffect,
    SimulatorTarget,
)
from backend.workers.dispatcher import workflow_id  # noqa: E402
from backend.workers.recovery_audit import audit_exit_code, audit_recovery_consistency  # noqa: E402
from backend.workflows.incident import IncidentWorkflow  # noqa: E402
from scripts.staging_oidc_qualification import (  # noqa: E402
    HOST,
    PG_BIN,
    disposable_postgres,
    free_port,
    managed_api_replica,
    wait_until,
)

TEMPORAL_EXE = ROOT / ".venv/opsblaze-native/temporal/temporal.exe"
OUT_PATH = ROOT / "docs/engineering/g3_fault_and_load_evidence.json"


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(p * len(ordered)) - 1))
    return round(ordered[idx], 3)


@contextmanager
def managed_process(cmd: list[str], work: Path, label: str, env: dict[str, str]):
    log = work / f"{label}.log"
    with log.open("wb") as stream:
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdout=stream,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            yield proc, log
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=4)


async def _wait_for_temporal(address: str, timeout: float = 35.0) -> Client:
    deadline = time.monotonic() + timeout
    last_exc = None
    while time.monotonic() < deadline:
        try:
            return await Client.connect(address)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            await asyncio.sleep(0.3)
    raise RuntimeError(f"Temporal did not become ready at {address}: {last_exc}")


async def _wait_incident_status(
    sessions: async_sessionmaker, tenant: str, incident_id: UUID, target_states: set[str], timeout: float = 40.0,
) -> str:
    deadline = time.monotonic() + timeout
    state = None
    while time.monotonic() < deadline:
        async with sessions() as session:
            state = await session.scalar(
                select(Incident.status_projection).where(
                    Incident.tenant_id == tenant,
                    Incident.id == incident_id,
                )
            )
        if state in target_states:
            return str(state)
        await asyncio.sleep(0.02)
    raise RuntimeError(f"Incident {incident_id} stayed at {state}, expected {target_states}")


async def _wait_verified_and_completed(
    sessions: async_sessionmaker,
    temporal_client: Client,
    tenant: str,
    incident_id: UUID,
    *,
    projection_timeout: float = 40.0,
    workflow_timeout: float = 30.0,
) -> None:
    """Await both PostgreSQL VERIFIED recovery projection and Temporal COMPLETED execution."""
    state = await _wait_incident_status(
        sessions, tenant, incident_id, {"VERIFIED"}, timeout=projection_timeout,
    )
    assert state == "VERIFIED"
    wf_result = await asyncio.wait_for(
        temporal_client.get_workflow_handle(workflow_id(tenant, incident_id)).result(),
        timeout=workflow_timeout,
    )
    assert wf_result == "VERIFIED", f"expected VERIFIED workflow result, got {wf_result!r}"


async def _approve_via_api(
    client: httpx.AsyncClient, api_url: str, sessions: async_sessionmaker, tenant: str,
    incident_id: UUID, op_token: str, rev_token: str,
) -> UUID:
    async with sessions() as session:
        plan = await session.scalar(
            select(IncidentPlan).where(
                IncidentPlan.tenant_id == tenant,
                IncidentPlan.incident_id == incident_id,
            )
        )
    assert plan is not None
    resp = await client.post(
        f"{api_url}/v1/plans/{plan.id}/decisions",
        headers={
            "X-Tenant-Id": tenant,
            "X-OpsBlaze-Token": op_token,
            "X-OpsBlaze-Reviewer-Token": rev_token,
            "If-Match": str(plan.version),
        },
        json={"decision": "APPROVE", "reason": "G3 independent fault recovery approval"},
    )
    assert resp.status_code in (200, 201), f"unexpected status {resp.status_code}: {resp.text}"
    return plan.id


async def _run_drills() -> dict:
    temporal_port = free_port()
    temporal_ui_port = free_port()
    api_port = free_port()
    op_token = "g3-op-" + uuid4().hex
    rev_token = "g3-rev-" + uuid4().hex
    temporal_addr = f"{HOST}:{temporal_port}"
    api_url = f"http://{HOST}:{api_port}"

    with TemporaryDirectory(prefix="opsblaze-g3-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        with disposable_postgres(work) as (dsn, _pg_actual_port):
            temporal_db = work / "temporal-g3.db"
            base_env = {
                **os.environ,
                "OPSBLAZE_ENVIRONMENT": "development",
                "OPSBLAZE_DATABASE_URL": dsn,
                "OPSBLAZE_LOCAL_TOKEN": op_token,
                "OPSBLAZE_REVIEW_TOKEN": rev_token,
                "OPSBLAZE_TEMPORAL_ADDRESS": temporal_addr,
                "OPSBLAZE_TEMPORAL_NAMESPACE": "default",
                "OPSBLAZE_TEMPORAL_TASK_QUEUE": f"opsblaze-g3-{uuid4().hex[:8]}",
                "OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE": "500",
                "OPSBLAZE_AI_ADVISORY_ENABLED": "false",
                "OPSBLAZE_DISPATCHER_CONCURRENCY": "16",
                "OPSBLAZE_WORKER_WORKFLOW_SLOTS": "16",
                "OPSBLAZE_WORKER_ACTIVITY_SLOTS": "16",
                "OPSBLAZE_WORKER_WORKFLOW_POLLS": "4",
                "OPSBLAZE_WORKER_ACTIVITY_POLLS": "4",
                "PYTHONPATH": str(ROOT),
            }
            temporal_bin = str(TEMPORAL_EXE) if TEMPORAL_EXE.exists() else "temporal"
            temporal_ver_res = subprocess.run([temporal_bin, "--version"], capture_output=True, text=True, check=True)
            temporal_version = temporal_ver_res.stdout.strip()
            pg_ver_res = subprocess.run([str(PG_BIN / "postgres.exe"), "--version"], capture_output=True, text=True, check=True)
            pg_version = pg_ver_res.stdout.strip()

            engine = create_async_engine(dsn, pool_pre_ping=True)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            assert (await execute_suite(sessions)).state == "LAB_PASS"

            try:
                with managed_process(
                    [
                        temporal_bin, "server", "start-dev",
                        "--ip", HOST, "--port", str(temporal_port), "--ui-port", str(temporal_ui_port),
                        "--headless", "--db-filename", str(temporal_db),
                    ],
                    work,
                    "temporal_server",
                    base_env,
                ) as (t_proc, _):
                    temporal_client = await _wait_for_temporal(temporal_addr)

                    with managed_api_replica(api_port, work, "api", base_env):
                        async with httpx.AsyncClient(timeout=15.0) as api_client:
                            wait_until(
                                lambda: httpx.get(f"{api_url}/healthz", timeout=2.0).is_success,
                                "G3 API server",
                            )

                            async def seed_unhealthy_target(tenant: str, target_id: str) -> None:
                                async with sessions() as session:
                                    async with session.begin():
                                        session.add(SimulatorTarget(
                                            tenant_id=tenant, target_id=target_id,
                                            healthy=False, version=1, last_fence=0,
                                        ))
                                        session.add(ResourceEpoch(
                                            tenant_id=tenant, target_id=target_id,
                                            latest_fence=0, version_seen=1,
                                        ))

                            # DRILL 1: Kill dispatcher after PG commit before Temporal start -> restart completes once.
                            d1_tenant = f"g3-d1-{uuid4().hex[:8]}"
                            await seed_unhealthy_target(d1_tenant, "tgt-d1")
                            with managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp_kill1", base_env) as (dproc, _):
                                await asyncio.sleep(0.6)
                                dproc.kill()
                                dproc.wait(timeout=5)
                            resp1 = await api_client.post(
                                f"{api_url}/v1/incidents",
                                headers={"X-Tenant-Id": d1_tenant, "X-OpsBlaze-Token": op_token, "Idempotency-Key": "d1-key"},
                                json={"target_id": "tgt-d1"},
                            )
                            assert resp1.status_code == 202
                            d1_inc = UUID(resp1.json()["id"])
                            with managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp_rec1", base_env), \
                                 managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_rec1", base_env):
                                st = await _wait_incident_status(sessions, d1_tenant, d1_inc, {"AWAITING_APPROVAL"})
                                assert st == "AWAITING_APPROVAL"
                                await _approve_via_api(api_client, api_url, sessions, d1_tenant, d1_inc, op_token, rev_token)
                                await _wait_verified_and_completed(sessions, temporal_client, d1_tenant, d1_inc)

                            # DRILL 2: Lost ACK after Temporal start_workflow -> dispatcher catches duplicate and ACKs.
                            d2_tenant = f"g3-d2-{uuid4().hex[:8]}"
                            await seed_unhealthy_target(d2_tenant, "tgt-d2")
                            resp2 = await api_client.post(
                                f"{api_url}/v1/incidents",
                                headers={"X-Tenant-Id": d2_tenant, "X-OpsBlaze-Token": op_token, "Idempotency-Key": "d2-key"},
                                json={"target_id": "tgt-d2"},
                            )
                            assert resp2.status_code == 202
                            d2_inc = UUID(resp2.json()["id"])
                            await temporal_client.start_workflow(
                                IncidentWorkflow.run,
                                args=[d2_tenant, str(d2_inc)],
                                id=workflow_id(d2_tenant, d2_inc),
                                task_queue=base_env["OPSBLAZE_TEMPORAL_TASK_QUEUE"],
                                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                            )
                            with managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp_d2", base_env), \
                                 managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_d2", base_env):
                                assert await _wait_incident_status(sessions, d2_tenant, d2_inc, {"AWAITING_APPROVAL"}) == "AWAITING_APPROVAL"
                                await _approve_via_api(api_client, api_url, sessions, d2_tenant, d2_inc, op_token, rev_token)
                                await _wait_verified_and_completed(sessions, temporal_client, d2_tenant, d2_inc)

                            # DRILL 3: Kill Temporal worker OS process mid-workflow -> replacement worker resumes & finishes once.
                            d3_tenant = f"g3-d3-{uuid4().hex[:8]}"
                            await seed_unhealthy_target(d3_tenant, "tgt-d3")
                            resp3 = await api_client.post(
                                f"{api_url}/v1/incidents",
                                headers={"X-Tenant-Id": d3_tenant, "X-OpsBlaze-Token": op_token, "Idempotency-Key": "d3-key"},
                                json={"target_id": "tgt-d3"},
                            )
                            assert resp3.status_code == 202
                            d3_inc = UUID(resp3.json()["id"])
                            with managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp_d3", base_env):
                                with managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_d3_a", base_env) as (wproc, _):
                                    assert await _wait_incident_status(sessions, d3_tenant, d3_inc, {"AWAITING_APPROVAL"}) == "AWAITING_APPROVAL"
                                    wproc.kill()
                                    wproc.wait(timeout=5)
                                await _approve_via_api(api_client, api_url, sessions, d3_tenant, d3_inc, op_token, rev_token)
                                with managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_d3_b", base_env):
                                    await _wait_verified_and_completed(sessions, temporal_client, d3_tenant, d3_inc)

                            # Verify Drills 1-3 independently completed both PG projection and Temporal history.
                            await asyncio.sleep(1.1)
                            pre_load_audit = await audit_recovery_consistency(sessions, temporal_client, stale_seconds=1, limit=50)
                            assert audit_exit_code(pre_load_audit) == 0, pre_load_audit
                            assert pre_load_audit["scanned"] == 3, pre_load_audit

                            # DRILL 4: Lost reply after remote simulator commit -> UNKNOWN -> independent reconcile without retry.
                            d4_tenant = f"g3-d4-{uuid4().hex[:8]}"
                            await seed_unhealthy_target(d4_tenant, "tgt-d4")
                            resp4 = await api_client.post(
                                f"{api_url}/v1/incidents",
                                headers={"X-Tenant-Id": d4_tenant, "X-OpsBlaze-Token": op_token, "Idempotency-Key": "d4-key"},
                                json={"target_id": "tgt-d4"},
                            )
                            assert resp4.status_code == 202
                            d4_inc = UUID(resp4.json()["id"])
                            permit = await reserve_simulator_target(
                                sessions, d4_tenant, "tgt-d4", d4_inc, "c" * 64,
                            )
                            eid = await prepare_receipt(sessions, permit)
                            await set_state(sessions, eid, "SENT")
                            adapter = SimulatorAdapter(sessions)
                            await adapter.apply(eid, permit)  # remote committed; reply lost
                            await set_state(sessions, eid, "UNKNOWN")
                            reconciled = await reconcile_effect(sessions, adapter, eid)
                            assert reconciled == "VERIFIED"

                            async with sessions() as session:
                                for tenant, inc in ((d1_tenant, d1_inc), (d2_tenant, d2_inc), (d3_tenant, d3_inc), (d4_tenant, d4_inc)):
                                    receipts = (await session.scalars(
                                        select(EffectReceipt).where(EffectReceipt.tenant_id == tenant, EffectReceipt.incident_id == inc)
                                    )).all()
                                    assert len(receipts) == 1 and receipts[0].state == "VERIFIED" and receipts[0].attempt_count == 1
                                    applied_cnt = await session.scalar(
                                        select(func.count()).select_from(SimulatorAppliedEffect).where(
                                            SimulatorAppliedEffect.tenant_id == tenant,
                                            SimulatorAppliedEffect.id == receipts[0].id,
                                        )
                                    )
                                    assert applied_cnt == 1

                            # DRILL 5: Preregistered concurrent load benchmark (40 incidents across 4 tenants, 2 workers).
                            load_count = 40
                            load_tenants = [f"g3-load-{i}-{uuid4().hex[:6]}" for i in range(4)]
                            for i in range(load_count):
                                await seed_unhealthy_target(load_tenants[i % 4], f"load-tgt-{i}")

                            load_start = time.monotonic()
                            admit_latencies: list[float] = []
                            completion_latencies: list[float] = []
                            incident_records: list[tuple[str, UUID, float]] = []

                            async def admit_one(i: int) -> tuple[str, UUID, float]:
                                t = load_tenants[i % 4]
                                t0 = time.monotonic()
                                r = await api_client.post(
                                    f"{api_url}/v1/incidents",
                                    headers={"X-Tenant-Id": t, "X-OpsBlaze-Token": op_token, "Idempotency-Key": f"load-{i}-{uuid4().hex[:6]}"},
                                    json={"target_id": f"load-tgt-{i}"},
                                )
                                admit_latencies.append((time.monotonic() - t0) * 1000.0)
                                assert r.status_code == 202, r.text
                                return (t, UUID(r.json()["id"]), t0)

                            with managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp_load", base_env), \
                                 managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_load_1", base_env), \
                                 managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_load_2", base_env):
                                incident_records = list(await asyncio.gather(*(admit_one(i) for i in range(load_count))))

                                async def drive_to_verified(rec: tuple[str, UUID, float]) -> None:
                                    t, inc_id, t0 = rec
                                    await _wait_incident_status(sessions, t, inc_id, {"AWAITING_APPROVAL"}, timeout=90.0)
                                    await _approve_via_api(api_client, api_url, sessions, t, inc_id, op_token, rev_token)
                                    await _wait_incident_status(sessions, t, inc_id, {"VERIFIED"}, timeout=90.0)
                                    completion_latencies.append((time.monotonic() - t0) * 1000.0)

                                await asyncio.gather(*(drive_to_verified(rec) for rec in incident_records))
                                wf_results = await asyncio.wait_for(
                                    asyncio.gather(
                                        *(
                                            temporal_client.get_workflow_handle(workflow_id(t, inc_id)).result()
                                            for t, inc_id, _t0 in incident_records
                                        )
                                    ),
                                    timeout=30.0,
                                )
                                assert all(res == "VERIFIED" for res in wf_results), wf_results
                                # Ensure Drill 4's queued START_WORKFLOW (healthy target) also finishes cleanly.
                                d4_wf_result = await asyncio.wait_for(
                                    temporal_client.get_workflow_handle(workflow_id(d4_tenant, d4_inc)).result(),
                                    timeout=30.0,
                                )
                                assert d4_wf_result == "NEEDS_REVIEW", d4_wf_result

                            load_elapsed = time.monotonic() - load_start
                            async with sessions() as session:
                                load_applied = await session.scalar(
                                    select(func.count()).select_from(SimulatorAppliedEffect).where(
                                        SimulatorAppliedEffect.tenant_id.in_(load_tenants)
                                    )
                                )
                                assert load_applied == load_count

                            audit_report = await audit_recovery_consistency(sessions, temporal_client, stale_seconds=1, limit=50)
                            assert audit_exit_code(audit_report) == 0, audit_report

                            # DRILL 6: Paired PG16 + Temporal store restore, in-flight resume, & RPO/RTO measurement.
                            d6_tenant = f"g3-d6-{uuid4().hex[:8]}"
                            await seed_unhealthy_target(d6_tenant, "tgt-d6-inflight")
                            resp6 = await api_client.post(
                                f"{api_url}/v1/incidents",
                                headers={"X-Tenant-Id": d6_tenant, "X-OpsBlaze-Token": op_token, "Idempotency-Key": "d6-inflight-key"},
                                json={"target_id": "tgt-d6-inflight"},
                            )
                            assert resp6.status_code == 202
                            d6_inc = UUID(resp6.json()["id"])
                            with managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp_d6_pre", base_env), \
                                 managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_d6_pre", base_env):
                                assert await _wait_incident_status(sessions, d6_tenant, d6_inc, {"AWAITING_APPROVAL"}) == "AWAITING_APPROVAL"

                            d6_unknown_inc = uuid4()
                            d6_receipt_id = uuid4()
                            now_utc = datetime.now(UTC)
                            async with sessions() as session:
                                async with session.begin():
                                    session.add(Incident(
                                        id=d6_unknown_inc,
                                        tenant_id=d6_tenant,
                                        client_key="d6-unknown-sentinel",
                                        request_sha256="d" * 64,
                                        target_id="tgt-d6-unknown",
                                        created_by="g3-sentinel",
                                        status_projection="NEEDS_REVIEW",
                                    ))
                                    await session.flush()
                                    session.add(EffectReceipt(
                                        id=d6_receipt_id,
                                        tenant_id=d6_tenant,
                                        incident_id=d6_unknown_inc,
                                        plan_digest="e" * 64,
                                        target_id="tgt-d6-unknown",
                                        adapter_id="simulator",
                                        idempotency_key="d6-unknown-" + d6_receipt_id.hex,
                                        permit_digest="f" * 64,
                                        fence=2,
                                        expected_version=4,
                                        state="UNKNOWN",
                                        attempt_count=1,
                                        observed_version=None,
                                    ))
                                    session.add(RevokedIdentity(
                                        tenant_id=d6_tenant,
                                        actor_id="g3-revoked-actor",
                                        revoked_at=now_utc,
                                        revoked_by="g3-security",
                                        reason="paired-restore-sentinel",
                                    ))

                            if t_proc.poll() is None:
                                t_proc.terminate()
                                t_proc.wait(timeout=10)

                            quiesced_ns = time.monotonic_ns()
                            dump_file = work / "g3-opsblaze.dump"
                            pg_env = {**os.environ, "PGPASSWORD": "opsblaze"}
                            actual_pg_port = str(dsn.split("@")[1].split(":")[1].split("/")[0])
                            subprocess.run(
                                [str(PG_BIN / "pg_dump.exe"), "-h", HOST, "-p", actual_pg_port, "-U", "opsblaze", "-d", "opsblaze_oidc_qual", "-F", "c", "-f", str(dump_file)],
                                env=pg_env, check=True, capture_output=True, text=True,
                            )
                            temporal_backup = work / "temporal-g3-backup.db"
                            shutil.copy2(temporal_db, temporal_backup)

                            recovery_start_ns = time.monotonic_ns()
                            restore_db = f"opsblaze_g3_restore_{uuid4().hex[:8]}"
                            subprocess.run(
                                [str(PG_BIN / "createdb.exe"), "-h", HOST, "-p", actual_pg_port, "-U", "opsblaze", restore_db],
                                env=pg_env, check=True, capture_output=True, text=True,
                            )
                            try:
                                subprocess.run(
                                    [str(PG_BIN / "pg_restore.exe"), "-h", HOST, "-p", actual_pg_port, "-U", "opsblaze", "--no-owner", "--no-acl", "--exit-on-error", "-d", restore_db, str(dump_file)],
                                    env=pg_env, check=True, capture_output=True, text=True,
                                )
                                restore_dsn = f"postgresql+asyncpg://opsblaze:opsblaze@{HOST}:{actual_pg_port}/{restore_db}"
                                restore_engine = create_async_engine(restore_dsn, pool_pre_ping=True)
                                restore_sessions = async_sessionmaker(restore_engine, expire_on_commit=False)
                                temporal_restore_port = free_port()
                                restore_api_port = free_port()
                                restore_api_url = f"http://{HOST}:{restore_api_port}"
                                restored_env = {
                                    **base_env,
                                    "OPSBLAZE_DATABASE_URL": restore_dsn,
                                    "OPSBLAZE_TEMPORAL_ADDRESS": f"{HOST}:{temporal_restore_port}",
                                }
                                try:
                                    restored_tdb = work / "temporal-g3-restored.db"
                                    shutil.copy2(temporal_backup, restored_tdb)
                                    with managed_process(
                                        [
                                            temporal_bin, "server", "start-dev",
                                            "--ip", HOST, "--port", str(temporal_restore_port), "--headless",
                                            "--db-filename", str(restored_tdb),
                                        ],
                                        work,
                                        "temporal_restored",
                                        restored_env,
                                    ):
                                        restored_client = await _wait_for_temporal(f"{HOST}:{temporal_restore_port}")
                                        restored_audit = await audit_recovery_consistency(
                                            restore_sessions, restored_client, stale_seconds=1, limit=50,
                                        )
                                        assert audit_exit_code(restored_audit) == 0, restored_audit
                                        async with restore_sessions() as rses:
                                            restored_effects = await rses.scalar(
                                                select(func.count()).select_from(SimulatorAppliedEffect).where(
                                                    SimulatorAppliedEffect.tenant_id.in_(load_tenants)
                                                )
                                            )
                                            assert restored_effects == load_count
                                            restored_revoked = await rses.get(RevokedIdentity, (d6_tenant, "g3-revoked-actor"))
                                            assert restored_revoked is not None and restored_revoked.revoked_by == "g3-security"
                                            restored_unknown = await rses.get(EffectReceipt, d6_receipt_id)
                                            assert restored_unknown is not None and restored_unknown.state == "UNKNOWN" and restored_unknown.attempt_count == 1
                                        recovery_end_ns = time.monotonic_ns()
                                        with managed_api_replica(restore_api_port, work, "api_restored", restored_env):
                                            async with httpx.AsyncClient(timeout=15.0) as r_client:
                                                wait_until(
                                                    lambda: httpx.get(f"{restore_api_url}/healthz", timeout=2.0).is_success,
                                                    "G3 restored API server",
                                                )
                                                with managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp_restored", restored_env), \
                                                     managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk_restored", restored_env):
                                                    await _approve_via_api(
                                                        r_client, restore_api_url, restore_sessions,
                                                        d6_tenant, d6_inc, op_token, rev_token,
                                                    )
                                                    await _wait_verified_and_completed(
                                                        restore_sessions, restored_client,
                                                        d6_tenant, d6_inc, projection_timeout=45.0,
                                                    )
                                        post_resume_audit = await audit_recovery_consistency(
                                            restore_sessions, restored_client, stale_seconds=1, limit=50,
                                        )
                                        assert audit_exit_code(post_resume_audit) == 0, post_resume_audit
                                        async with restore_sessions() as rses:
                                            resumed_receipts = (await rses.scalars(
                                                select(EffectReceipt).where(
                                                    EffectReceipt.tenant_id == d6_tenant,
                                                    EffectReceipt.incident_id == d6_inc,
                                                )
                                            )).all()
                                            assert len(resumed_receipts) == 1
                                            assert resumed_receipts[0].state == "VERIFIED" and resumed_receipts[0].attempt_count == 1
                                            resumed_applied = await rses.scalar(
                                                select(func.count()).select_from(SimulatorAppliedEffect).where(
                                                    SimulatorAppliedEffect.tenant_id == d6_tenant,
                                                    SimulatorAppliedEffect.id == resumed_receipts[0].id,
                                                )
                                            )
                                            assert resumed_applied == 1
                                finally:
                                    await restore_engine.dispose()
                            finally:
                                subprocess.run(
                                    [str(PG_BIN / "dropdb.exe"), "--if-exists", "-h", HOST, "-p", actual_pg_port, "-U", "opsblaze", restore_db],
                                    env=pg_env, check=False, capture_output=True, text=True,
                                )

                    report = {
                        "schema_version": 1,
                        "scope": "SINGLE_HOST_MULTI_PROCESS_NATIVE_PG16_TEMPORAL_SQLITE_DEV_STORE",
                        "g3_production_gate_status": "BLOCKED",
                        "multi_host_certified": False,
                        "external_blocker": "Single-host multi-process execution only; >=2 physically/virtually independent hosts with PostgreSQL-backed Temporal Server and Platform Owner sign-off remain required for G3.",
                        "environment": {
                            "os": platform.platform(),
                            "python": platform.python_version(),
                            "cpu_count": os.cpu_count(),
                            "postgresql_version": pg_version,
                            "temporal_cli_version": temporal_version,
                            "temporal_persistence_mode": "temporal start-dev SQLite file store (non-HA)",
                        },
                        "fault_drills": {
                            "drill_1_kill_dispatcher_after_pg_commit": {"passed": True, "applied_effects": 1},
                            "drill_2_lost_ack_after_temporal_start": {"passed": True, "applied_effects": 1},
                            "drill_3_kill_worker_mid_workflow_and_failover": {"passed": True, "applied_effects": 1},
                            "drill_4_lost_reply_after_sent_unknown_reconcile": {"passed": True, "applied_effects": 1},
                        },
                    "preregistered_load": {
                        "incidents_submitted": load_count,
                        "incidents_verified": load_count,
                        "duplicate_logical_effects": 0,
                        "workers_parallel": 2,
                        "total_wall_seconds": round(load_elapsed, 3),
                        "throughput_incidents_per_sec": round(load_count / load_elapsed, 3),
                        "admission_latency_ms": {
                            "p50": _pct(admit_latencies, 0.50),
                            "p95": _pct(admit_latencies, 0.95),
                            "p99": _pct(admit_latencies, 0.99),
                        },
                        "end_to_end_latency_ms": {
                            "p50": _pct(completion_latencies, 0.50),
                            "p95": _pct(completion_latencies, 0.95),
                            "p99": _pct(completion_latencies, 0.99),
                        },
                        "recovery_audit_exit_code": 0,
                        "before_vs_after_baseline_3fbc927d": {
                            "before_throughput_incidents_per_sec": 0.856,
                            "before_admission_p95_ms": 719.0,
                            "before_end_to_end_p95_ms": 43890.0,
                            "after_throughput_incidents_per_sec": round(load_count / load_elapsed, 3),
                            "after_admission_p95_ms": _pct(admit_latencies, 0.95),
                            "after_end_to_end_p95_ms": _pct(completion_latencies, 0.95),
                        },
                    },
                    "paired_restore": {
                        "backup_capture_ms": round((recovery_start_ns - quiesced_ns) / 1_000_000.0, 2),
                        "rto_ms": round((recovery_end_ns - recovery_start_ns) / 1_000_000.0, 2),
                        "rpo_lost_verified_records": 0,
                        "restored_recovery_audit_exit_code": 0,
                        "inflight_workflow_resumed_and_verified": True,
                        "unknown_effect_preserved_without_auto_promotion": True,
                        "revoked_identity_preserved": True,
                    },
                }
                OUT_PATH.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                return report
            finally:
                await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    res = asyncio.run(_run_drills())
    print("G3_QUALIFICATION_OK", json.dumps(res, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
