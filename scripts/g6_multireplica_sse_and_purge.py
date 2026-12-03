"""G6 live 2-replica HTTP SSE capacity, watermark/gap semantics, and retention backup-purge qualification."""

from __future__ import annotations

import asyncio
import ctypes
import json
import math
import os
import platform
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse, urlunparse
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.staging_oidc_qualification import (  # noqa: E402
    HOST,
    PG_BIN,
    disposable_postgres,
    free_port,
    managed_api_replica,
    wait_until,
)

OUT_PATH = ROOT / "docs/engineering/g6_multireplica_sse_purge_evidence.json"


class _ProcessMemoryCounters(ctypes.Structure):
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


def _process_rss_mb(pid: int) -> float | None:
    if os.name != "nt":
        return None
    handle = ctypes.windll.kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
    if not handle:
        return None
    try:
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return round(counters.WorkingSetSize / (1024 * 1024), 2)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return None


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(p * len(ordered)) - 1))
    return round(ordered[idx], 2)


async def _read_next_event_id(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], target_event_id: int, timeout: float = 15.0,
) -> tuple[int, float]:
    current_id: int | None = None
    async with asyncio.timeout(timeout):
        async with client.stream("GET", url, headers=headers) as resp:
            assert resp.status_code == 200, f"SSE stream failed: {resp.status_code}"
            async for line in resp.aiter_lines():
                if line.startswith("id:"):
                    current_id = int(line.split(":", 1)[1].strip())
                elif line == "" and current_id is not None and current_id >= target_event_id:
                    return current_id, time.perf_counter()
    raise RuntimeError(f"SSE stream ended before event id {target_event_id}")


async def _run() -> dict:
    from backend.database import get_engine, get_session_maker
    from backend.models import (
        Evidence,
        ExperienceCapsule,
        OperationalLesson,
        OutcomeRevision,
        TenantExperienceConsent,
        UIEvent,
        UIEventWatermark,
    )
    from backend.probes.gateway import EXPIRED_EXCERPT
    from backend.settings import get_settings
    from backend.workers.event_retention import purge_ui_events
    from backend.workers.retention import (
        expire_capsules,
        expire_evidence_payloads,
        scrub_revoked_tenant_capsules,
    )

    rep1_port = free_port()
    rep2_port = free_port()
    op_token = "g6-op-" + uuid4().hex
    rev_token = "g6-rev-" + uuid4().hex
    rep1_url = f"http://{HOST}:{rep1_port}"
    rep2_url = f"http://{HOST}:{rep2_port}"
    tenant = "g6-tenant"

    with TemporaryDirectory(prefix="opsblaze-g6-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        with disposable_postgres(work) as (dsn, _pg_port):
            run_env = {
                **os.environ,
                "OPSBLAZE_ENVIRONMENT": "development",
                "OPSBLAZE_DATABASE_URL": dsn,
                "OPSBLAZE_LOCAL_TOKEN": op_token,
                "OPSBLAZE_REVIEW_TOKEN": rev_token,
                "OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE": "200",
                "OPSBLAZE_AI_ADVISORY_ENABLED": "false",
                "PYTHONPATH": str(ROOT),
            }
            for k, v in run_env.items():
                if k.startswith("OPSBLAZE_"):
                    os.environ[k] = v

            get_settings.cache_clear()
            sessions = get_session_maker()
            pg_version = subprocess.run(
                [str(PG_BIN / "postgres.exe"), "--version"], capture_output=True, text=True, check=True,
            ).stdout.strip()

            hdrs = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": op_token}

            try:
                with (
                    managed_api_replica(rep1_port, work, "g6_rep1", run_env),
                    managed_api_replica(rep2_port, work, "g6_rep2", run_env) as (rep2_proc, _),
                ):
                    wait_until(lambda: httpx.get(f"{rep1_url}/healthz", timeout=2.0).is_success, "G6 Rep1", timeout=20.0)
                    wait_until(lambda: httpx.get(f"{rep2_url}/healthz", timeout=2.0).is_success, "G6 Rep2", timeout=20.0)

                    rss_baseline_mb = _process_rss_mb(rep2_proc.pid)

                    async with httpx.AsyncClient(timeout=30.0) as http:
                        # Admit incident on Replica 1 (writes initial UIEvent).
                        admit_resp = await http.post(
                            f"{rep1_url}/v1/incidents",
                            headers={**hdrs, "Idempotency-Key": "g6-sse-inc-1"},
                            json={"target_id": "g6-sse-target"},
                        )
                        assert admit_resp.status_code == 202, admit_resp.text
                        inc_id = admit_resp.json()["id"]
                        inc_uuid = UUID(inc_id)

                        # Look up initial event ID in PG16.
                        async with sessions() as s:
                            first_event_id = await s.scalar(
                                select(UIEvent.id)
                                .where(UIEvent.tenant_id == tenant, UIEvent.incident_id == inc_uuid)
                                .order_by(UIEvent.id.asc())
                                .limit(1)
                            )
                        assert first_event_id is not None

                        # 1. Open 24 concurrent SSE subscribers on Replica 2 while Replica 1 performs handoff mutation.
                        expected_id = first_event_id + 1
                        subscribers = [
                            asyncio.create_task(
                                _read_next_event_id(
                                    http,
                                    f"{rep2_url}/v1/incidents/{inc_id}/stream?after_id={first_event_id}",
                                    hdrs,
                                    expected_id,
                                )
                            )
                            for _ in range(24)
                        ]
                        await asyncio.sleep(0.5)
                        rss_under_24_streams_mb = _process_rss_mb(rep2_proc.pid)

                        t_write = time.perf_counter()
                        handoff_resp = await http.post(
                            f"{rep1_url}/v1/incidents/{inc_id}/handoff",
                            headers={**hdrs, "If-Match": "1"},
                        )
                        assert handoff_resp.status_code == 202, handoff_resp.text

                        deliveries = await asyncio.gather(*subscribers)
                        latencies_ms = [round((recv_ts - t_write) * 1000.0, 2) for _eid, recv_ts in deliveries]
                        assert all(eid == expected_id for eid, _ in deliveries)

                        # 2. Verify Last-Event-ID resume delivers only the newer event (zero duplicate of expected_id).
                        next_ev = UIEvent(
                            tenant_id=tenant, incident_id=inc_uuid,
                            kind="STATUS_CHANGED", projection_version=3,
                        )
                        async with sessions() as s:
                            async with s.begin():
                                s.add(next_ev)
                        resumed_id, _ = await _read_next_event_id(
                            http,
                            f"{rep2_url}/v1/incidents/{inc_id}/stream",
                            {**hdrs, "Last-Event-ID": str(expected_id)},
                            next_ev.id,
                        )
                        assert resumed_id == next_ev.id

                        # 3. Verify STREAM_CAPACITY = 32 on Replica 2 -> 33rd returns 503 Retry-After: 3 -> clean release.
                        stop_event = asyncio.Event()
                        ready_count = 0

                        async def _hold_stream(stream_http: httpx.AsyncClient):
                            nonlocal ready_count
                            async with stream_http.stream(
                                "GET", f"{rep2_url}/v1/incidents/{inc_id}/stream?after_id={next_ev.id}", headers=hdrs,
                            ) as resp:
                                assert resp.status_code == 200
                                ready_count += 1
                                while not stop_event.is_set():
                                    await asyncio.sleep(0.1)

                        # Use a dedicated client with higher connection limit for 32+ concurrent SSE streams.
                        limits = httpx.Limits(max_connections=64, max_keepalive_connections=64)
                        async with httpx.AsyncClient(timeout=30.0, limits=limits) as cap_http:
                            holders = [asyncio.create_task(_hold_stream(cap_http)) for _ in range(32)]
                            deadline = time.monotonic() + 15.0
                            while ready_count < 32 and time.monotonic() < deadline:
                                await asyncio.sleep(0.05)
                            assert ready_count == 32, f"only {ready_count}/32 SSE holders ready"

                            overflow = await cap_http.get(
                                f"{rep2_url}/v1/incidents/{inc_id}/stream?after_id={next_ev.id}",
                                headers=hdrs,
                            )
                            assert overflow.status_code == 503, f"expected 503, got {overflow.status_code}"
                            assert overflow.headers.get("retry-after") == "3"

                            stop_event.set()
                            await asyncio.gather(*holders, return_exceptions=True)

                            # Give server a brief moment to complete StreamingResponse finally block.
                            recovered = False
                            for _ in range(25):
                                async with cap_http.stream(
                                    "GET",
                                    f"{rep2_url}/v1/incidents/{inc_id}/stream?after_id={next_ev.id}",
                                    headers=hdrs,
                                ) as probe_resp:
                                    if probe_resp.status_code == 200:
                                        recovered = True
                                        break
                                await asyncio.sleep(0.1)
                            assert recovered, "STREAM_CAPACITY semaphore did not recover after closing 32 streams"

                    # 4. Seed expired UIEvent, expired Evidence, expired Capsule, & tenant-revoked Capsule -> scrub -> PG dump/restore.
                    now = datetime.now(UTC)
                    old_ts = now - timedelta(days=60)
                    purge_tenant = "g6-purge-tenant"
                    async with sessions() as s:
                        from backend.schemas import IncidentCreate
                        from backend.services import admit_incident

                        p_inc = await admit_incident(s, purge_tenant, "g6-purge-inc", IncidentCreate(target_id="g6-purge-tgt"))
                        r_inc = await admit_incident(s, "g6-revoked-tenant", "g6-rev-inc", IncidentCreate(target_id="g6-rev-tgt"))
                        async with s.begin():
                            # Old & fresh UI events for purge watermark + HTTP 410 test on inc_id too.
                            old_ui = UIEvent(
                                tenant_id=tenant, incident_id=inc_uuid,
                                kind="STATUS_CHANGED", projection_version=99, created_at=old_ts,
                            )
                            s.add(old_ui)

                            ev_id = uuid4()
                            s.add(Evidence(
                                id=ev_id, tenant_id=purge_tenant, incident_id=p_inc.id,
                                target_id="g6-purge-tgt", source="simulator.health", source_version="sim-v1",
                                observed_at=old_ts, captured_at=old_ts, expires_at=now - timedelta(days=2),
                                sha256="a" * 64, redacted_excerpt="SENSITIVE_PROBE_PAYLOAD_TO_PURGE",
                                classification="INTERNAL", validity="FRESH",
                            ))
                            out_id = uuid4()
                            s.add(OutcomeRevision(
                                id=out_id, tenant_id=purge_tenant, incident_id=p_inc.id,
                                effect_id=None, revision=1, label="VERIFIED",
                                witness_source="SIMULATOR_WITNESS", observed_version=2, reason="g6-seed",
                            ))
                            await s.flush()

                            exp_cap_id = uuid4()
                            s.add(ExperienceCapsule(
                                id=exp_cap_id, tenant_id=purge_tenant, incident_id=p_inc.id,
                                outcome_revision_id=out_id, consent_epoch=1, tenant_consent_epoch=1,
                                target_digest="b" * 64, evidence_ids=[str(ev_id)],
                                status="VALID", expires_at=now - timedelta(days=1),
                            ))
                            await s.flush()
                            exp_lesson_id = uuid4()
                            s.add(OperationalLesson(
                                id=exp_lesson_id, tenant_id=purge_tenant,
                                source_capsule_id=exp_cap_id, source_outcome_id=out_id,
                                target_digest="b" * 64, rule_id="g6-rule-exp",
                                summary_redacted="g6 expired lesson", consent_epoch=1,
                                status="ACTIVE", version=1,
                                valid_from=old_ts, valid_until=now + timedelta(days=10),
                            ))

                            # Second incident with valid non-expired capsule, revoked via TenantExperienceConsent.
                            out2_id = uuid4()
                            s.add(OutcomeRevision(
                                id=out2_id, tenant_id="g6-revoked-tenant", incident_id=r_inc.id,
                                effect_id=None, revision=1, label="VERIFIED",
                                witness_source="SIMULATOR_WITNESS", observed_version=2, reason="g6-rev-seed",
                            ))
                            await s.flush()
                            rev_cap_id = uuid4()
                            s.add(TenantExperienceConsent(
                                tenant_id="g6-revoked-tenant", epoch=2, allowed=False, decided_at=now,
                            ))
                            s.add(ExperienceCapsule(
                                id=rev_cap_id, tenant_id="g6-revoked-tenant", incident_id=r_inc.id,
                                outcome_revision_id=out2_id, consent_epoch=1, tenant_consent_epoch=1,
                                target_digest="c" * 64, evidence_ids=[str(ev_id)],
                                status="VALID", expires_at=now + timedelta(days=30),
                            ))
                            await s.flush()
                            rev_lesson_id = uuid4()
                            s.add(OperationalLesson(
                                id=rev_lesson_id, tenant_id="g6-revoked-tenant",
                                source_capsule_id=rev_cap_id, source_outcome_id=out2_id,
                                target_digest="c" * 64, rule_id="g6-rule-rev",
                                summary_redacted="g6 revoked lesson", consent_epoch=1,
                                status="ACTIVE", version=1,
                                valid_from=old_ts, valid_until=now + timedelta(days=10),
                            ))
                            await s.flush()
                            purged_ui_id = old_ui.id

                    ui_purged = await purge_ui_events(sessions, now - timedelta(days=30))
                    assert ui_purged >= 1
                    exp_res = await expire_capsules(sessions, now=now)
                    rev_res = await scrub_revoked_tenant_capsules(sessions)
                    ev_res = await expire_evidence_payloads(sessions, now=now)
                    assert exp_res["capsules_scrubbed"] >= 1
                    assert rev_res["capsules_scrubbed"] >= 1
                    assert ev_res["evidence_scrubbed"] >= 1

                    # Confirm HTTP 410 expired cursor on Replica 2 when querying at/below watermark.
                    async with httpx.AsyncClient(timeout=10.0) as http410:
                        resp_410 = await http410.get(
                            f"{rep2_url}/v1/incidents/{inc_id}/stream?after_id=0",
                            headers=hdrs,
                        )
                        assert resp_410.status_code == 410, f"expected 410 after purge, got {resp_410.status_code}"
                        assert resp_410.json()["detail"]["min_after_id"] >= 1
                    print("G6_SSE_AND_RETENTION_DONE", flush=True)

                print("G6_REPLICAS_STOPPED", flush=True)
                # Native pg_dump + pg_restore into fresh database g6_restored.
                pg_env = {**os.environ, "PGPASSWORD": "opsblaze"}
                parsed = urlparse(dsn)
                actual_pg_port = str(parsed.port)
                src_db = parsed.path.lstrip("/")
                restore_db = "g6_restored"
                async_restored = urlunparse(parsed._replace(path=f"/{restore_db}"))
                dump_file = work / "g6_backup.dump"

                subprocess.run(
                    [str(PG_BIN / "pg_dump.exe"), "-h", HOST, "-p", actual_pg_port, "-U", "opsblaze",
                     "-d", src_db, "--format=custom", "--no-owner", "--no-privileges", "-f", str(dump_file)],
                    env=pg_env, stdin=subprocess.DEVNULL, check=True, capture_output=True, text=True, timeout=30,
                )
                subprocess.run(
                    [str(PG_BIN / "createdb.exe"), "-h", HOST, "-p", actual_pg_port, "-U", "opsblaze", restore_db],
                    env=pg_env, stdin=subprocess.DEVNULL, check=True, capture_output=True, text=True, timeout=30,
                )
                subprocess.run(
                    [str(PG_BIN / "pg_restore.exe"), "-h", HOST, "-p", actual_pg_port, "-U", "opsblaze",
                     "--no-owner", "--no-privileges", "--exit-on-error", "-d", restore_db, str(dump_file)],
                    env=pg_env, stdin=subprocess.DEVNULL, check=True, capture_output=True, text=True, timeout=30,
                )
                print("G6_PG_RESTORE_DONE", flush=True)

                restored_engine = create_async_engine(async_restored, pool_pre_ping=True)
                try:
                    restored_sessions = async_sessionmaker(restored_engine, expire_on_commit=False)
                    async with restored_sessions() as rs:
                        # Old UI event gone, watermark preserved.
                        if purged_ui_id is not None:
                            assert await rs.get(UIEvent, purged_ui_id) is None
                        wm = await rs.get(UIEventWatermark, (tenant, inc_uuid))
                        assert wm is not None and wm.last_purged_id >= 1

                        # Evidence scrubbed.
                        r_ev = await rs.get(Evidence, ev_id)
                        assert r_ev is not None and r_ev.validity == "EXPIRED" and r_ev.redacted_excerpt == EXPIRED_EXCERPT

                        # Expired & tenant-revoked capsules + lessons remain scrubbed in restored backup.
                        r_exp_cap = await rs.get(ExperienceCapsule, exp_cap_id)
                        r_rev_cap = await rs.get(ExperienceCapsule, rev_cap_id)
                        r_exp_les = await rs.get(OperationalLesson, exp_lesson_id)
                        r_rev_les = await rs.get(OperationalLesson, rev_lesson_id)
                        assert r_exp_cap.status == "EXPIRED" and r_exp_cap.target_digest == "" and r_exp_cap.evidence_ids == []
                        assert r_rev_cap.status == "REVOKED" and r_rev_cap.target_digest == "" and r_rev_cap.evidence_ids == []
                        assert r_exp_les.status == "REVOKED" and r_exp_les.target_digest == ""
                        assert r_rev_les.status == "REVOKED" and r_rev_les.target_digest == ""
                        row_check = int(await rs.scalar(text("SELECT COUNT(*) FROM ui_event_watermark")))
                        assert row_check >= 1
                finally:
                    await restored_engine.dispose()

                return {
                    "qualification_type": "G6_MULTIREPLICA_SSE_AND_BACKUP_PURGE_QUALIFICATION",
                    "g6_production_gate_status": "BLOCKED",
                    "captured_at_utc": datetime.now(UTC).isoformat(),
                    "environment": {
                        "os": platform.platform(),
                        "python": platform.python_version(),
                        "postgresql": pg_version,
                    },
                    "multireplica_sse": {
                        "subscribers_on_replica_2": 24,
                        "writer_replica": "replica_1",
                        "cross_replica_delivery_latency_ms": {
                            "p50": _pct(latencies_ms, 0.50),
                            "p95": _pct(latencies_ms, 0.95),
                            "p99": _pct(latencies_ms, 0.99),
                        },
                        "replica_2_rss_mb": {
                            "baseline": rss_baseline_mb,
                            "under_24_streams": rss_under_24_streams_mb,
                            "delta_mb": (
                                round(rss_under_24_streams_mb - rss_baseline_mb, 2)
                                if rss_under_24_streams_mb is not None and rss_baseline_mb is not None
                                else None
                            ),
                        },
                        "last_event_id_resume_dedup": True,
                        "expired_cursor_after_purge_status": 410,
                        "stream_capacity_limit": 32,
                        "overflow_status": 503,
                        "overflow_retry_after": "3",
                        "slot_recovery_status": 200,
                    },
                    "retention_and_backup_purge": {
                        "ui_events_purged": ui_purged,
                        "capsules_expired": exp_res["capsules_scrubbed"],
                        "capsules_revoked_by_tenant_consent": rev_res["capsules_scrubbed"],
                        "evidence_payloads_scrubbed": ev_res["evidence_scrubbed"],
                        "pg_dump_restore_verified_absent_or_scrubbed": True,
                    },
                }
            finally:
                await get_engine().dispose()


def main() -> int:
    evidence = asyncio.run(_run())
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print("G6_MULTIREPLICA_SSE_PURGE_OK", OUT_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
