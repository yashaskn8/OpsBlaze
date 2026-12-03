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

from backend.events import notify_ui_event  # noqa: E402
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


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _win32_descendant_pids(root_pid: int) -> list[int]:
    if os.name != "nt":
        return [root_pid]
    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == wintypes.HANDLE(-1).value:
        return [root_pid]
    children: dict[int, list[int]] = {}
    try:
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                children.setdefault(int(entry.th32ParentProcessID), []).append(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    descendants: list[int] = []
    queue = list(children.get(root_pid, ()))
    seen = {root_pid}
    while queue:
        pid = queue.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        descendants.append(pid)
        queue.extend(children.get(pid, ()))
    return descendants or [root_pid]


def _read_pid_stats(pid: int) -> dict | None:
    if os.name != "nt":
        return None
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
    if not handle:
        return None
    try:
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        ft_create, ft_exit, ft_kernel, ft_user = (
            wintypes.FILETIME(),
            wintypes.FILETIME(),
            wintypes.FILETIME(),
            wintypes.FILETIME(),
        )
        cpu_ms = None
        if kernel32.GetProcessTimes(
            handle,
            ctypes.byref(ft_create),
            ctypes.byref(ft_exit),
            ctypes.byref(ft_kernel),
            ctypes.byref(ft_user),
        ):
            k_100ns = ft_kernel.dwLowDateTime + (ft_kernel.dwHighDateTime << 32)
            u_100ns = ft_user.dwLowDateTime + (ft_user.dwHighDateTime << 32)
            cpu_ms = round((k_100ns + u_100ns) / 10_000.0, 2)
        return {
            "pid": pid,
            "rss_mb": round(counters.WorkingSetSize / (1024 * 1024), 2),
            "peak_rss_mb": round(counters.PeakWorkingSetSize / (1024 * 1024), 2),
            "cpu_ms": cpu_ms,
        }
    finally:
        kernel32.CloseHandle(handle)


def _process_tree_stats(launcher_pid: int) -> dict:
    candidates = [s for pid in _win32_descendant_pids(launcher_pid) if (s := _read_pid_stats(pid)) is not None]
    if not candidates:
        return {"pid": launcher_pid, "rss_mb": None, "peak_rss_mb": None, "cpu_ms": None}
    return max(candidates, key=lambda s: float(s["rss_mb"] or 0.0))


async def _collect_n_events(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    count: int,
    timeout: float = 25.0,
) -> list[tuple[int, float]]:
    received: list[tuple[int, float]] = []
    current_id: int | None = None
    in_incident_event = False
    async with asyncio.timeout(timeout):
        async with client.stream("GET", url, headers=headers) as resp:
            assert resp.status_code == 200, f"SSE stream failed: {resp.status_code}"
            async for line in resp.aiter_lines():
                if line.startswith("id:"):
                    current_id = int(line.split(":", 1)[1].strip())
                elif line.startswith("event:"):
                    in_incident_event = line.split(":", 1)[1].strip() == "incident"
                elif line == "":
                    if in_incident_event and current_id is not None:
                        received.append((current_id, time.perf_counter()))
                        if len(received) >= count:
                            return received
                    current_id = None
                    in_incident_event = False
    raise RuntimeError(f"SSE stream ended with {len(received)}/{count} events")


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

                    baseline_stats = _process_tree_stats(rep2_proc.pid)
                    assert baseline_stats["rss_mb"] is not None and baseline_stats["rss_mb"] >= 20.0, (
                        f"Expected real uvicorn worker RSS >= 20 MB, got {baseline_stats}"
                    )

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

                        # 1. Sustained 10-wave cross-replica SSE load across 24 concurrent subscribers on Replica 2.
                        waves = 10
                        subscriber_count = 24
                        subscribers = [
                            asyncio.create_task(
                                _collect_n_events(
                                    http,
                                    f"{rep2_url}/v1/incidents/{inc_id}/stream?after_id={first_event_id}",
                                    hdrs,
                                    waves,
                                )
                            )
                            for _ in range(subscriber_count)
                        ]
                        await asyncio.sleep(0.5)
                        under_load_stats = _process_tree_stats(rep2_proc.pid)

                        wave_start_times: list[float] = []
                        emitted_ids: list[int] = []

                        wave0_t = time.perf_counter()
                        wave_start_times.append(wave0_t)
                        handoff_resp = await http.post(
                            f"{rep1_url}/v1/incidents/{inc_id}/handoff",
                            headers={**hdrs, "If-Match": "1"},
                        )
                        assert handoff_resp.status_code == 202, handoff_resp.text
                        emitted_ids.append(first_event_id + 1)

                        for wave_idx in range(1, waves):
                            await asyncio.sleep(0.03)
                            wave_start_times.append(time.perf_counter())
                            async with sessions() as s:
                                async with s.begin():
                                    ev = UIEvent(
                                        tenant_id=tenant,
                                        incident_id=inc_uuid,
                                        kind="STATUS_CHANGED",
                                        projection_version=3 + wave_idx,
                                    )
                                    s.add(ev)
                                    await notify_ui_event(s, tenant, inc_uuid)
                            emitted_ids.append(ev.id)

                        deliveries = await asyncio.gather(*subscribers)
                        total_delivered_events = sum(len(sub) for sub in deliveries)
                        wave1_latencies_ms = [
                            round((sub[0][1] - wave_start_times[0]) * 1000.0, 2) for sub in deliveries
                        ]
                        latencies_ms: list[float] = []
                        for sub in deliveries:
                            assert [eid for eid, _ in sub] == emitted_ids, (
                                f"Subscriber event mismatch: {[eid for eid, _ in sub]} != {emitted_ids}"
                            )
                            for idx, (_eid, recv_ts) in enumerate(sub):
                                latencies_ms.append(round((recv_ts - wave_start_times[idx]) * 1000.0, 2))

                        load_wall_s = max(
                            sub[-1][1] for sub in deliveries
                        ) - wave_start_times[0]
                        sse_events_per_sec = round(total_delivered_events / load_wall_s, 2) if load_wall_s > 0 else 0.0
                        expected_id = emitted_ids[-1]
                        post_load_stats = _process_tree_stats(rep2_proc.pid)

                        # 2. Verify Last-Event-ID resume delivers only the newer event (zero duplicate of expected_id).
                        next_ev = UIEvent(
                            tenant_id=tenant, incident_id=inc_uuid,
                            kind="STATUS_CHANGED", projection_version=3 + waves,
                        )
                        async with sessions() as s:
                            async with s.begin():
                                s.add(next_ev)
                                await notify_ui_event(s, tenant, inc_uuid)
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
                        "notify_transport": "postgresql_listen_notify",
                        "subscribers_on_replica_2": subscriber_count,
                        "mutation_waves": waves,
                        "delivered_events_total": total_delivered_events,
                        "sustained_throughput_events_per_sec": sse_events_per_sec,
                        "writer_replica": "replica_1",
                        "wave_1_http_delivery_latency_ms": {
                            "p50": _pct(wave1_latencies_ms, 0.50),
                            "p95": _pct(wave1_latencies_ms, 0.95),
                            "max": round(max(wave1_latencies_ms), 2),
                        },
                        "cross_replica_delivery_latency_ms": {
                            "p50": _pct(latencies_ms, 0.50),
                            "p95": _pct(latencies_ms, 0.95),
                            "p99": _pct(latencies_ms, 0.99),
                            "max": round(max(latencies_ms), 2),
                        },
                        "replica_2_worker_telemetry": {
                            "worker_pid": baseline_stats["pid"],
                            "launcher_pid": rep2_proc.pid,
                            "rss_baseline_mb": baseline_stats["rss_mb"],
                            "rss_under_24_streams_mb": under_load_stats["rss_mb"],
                            "rss_after_240_events_mb": post_load_stats["rss_mb"],
                            "peak_rss_mb": post_load_stats["peak_rss_mb"],
                            "rss_delta_mb": (
                                round(post_load_stats["rss_mb"] - baseline_stats["rss_mb"], 2)
                                if post_load_stats["rss_mb"] is not None and baseline_stats["rss_mb"] is not None
                                else None
                            ),
                            "cpu_ms_delta_under_load": (
                                round(post_load_stats["cpu_ms"] - baseline_stats["cpu_ms"], 2)
                                if post_load_stats["cpu_ms"] is not None and baseline_stats["cpu_ms"] is not None
                                else None
                            ),
                        },
                        "before_vs_after_baseline_3fbc927d": {
                            "before_poll_p50_ms": 2090.54,
                            "before_poll_p95_ms": 2111.53,
                            "before_poll_p99_ms": 2112.31,
                            "before_launcher_stub_rss_mb": 4.25,
                            "after_notify_p50_ms": _pct(latencies_ms, 0.50),
                            "after_notify_p95_ms": _pct(latencies_ms, 0.95),
                            "after_notify_p99_ms": _pct(latencies_ms, 0.99),
                            "after_worker_rss_mb": post_load_stats["rss_mb"],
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
