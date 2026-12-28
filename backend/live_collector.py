"""Continuous read-only runtime telemetry collector for authorized infrastructure targets.

Collects genuine live observations from authorized local/private targets (Apache Airflow
REST API, PostgreSQL pg_stat_activity/pg_stat_database, structured application log files,
local process/network telemetry, and OpenTelemetry HTTP/JSON OTLP metrics), normalizes
every observation into signed SecurityEventV2 records with end-to-end provenance, and
ingests them into OpsBlaze's PostgreSQL titan_ingest pipeline.

Strictly read-only: never executes mutations, never scans external networks, and never
emits raw credentials or PII into canonical events.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_connectors import pseudonymize, sign_events_batch
from backend.security_ingest import (
    IngestMetrics,
    SecurityEventV2,
    ingest_with_receipt,
)

# Match genuine structured error levels or unhandled Python/SQLAlchemy tracebacks,
# NOT benign INFO lines that happen to mention the word "exception" or "error".
_LOG_ERROR_RE = re.compile(
    r"(?:(?:^|[\s}\]])(?:ERROR|CRITICAL|FATAL)(?:[\s:-]|$)|^Traceback \(most recent call last\):|\bOperationalError:)"
)
_LOG_RETRY_RE = re.compile(r"\b(up_for_retry|Marking task as UP_FOR_RETRY|retrying)\b", re.IGNORECASE)
_LOG_CONFIG_RE = re.compile(
    r"\b(AirflowConfig|reload|DAG file version|config_change|Completed loading of configuration file)\b",
    re.IGNORECASE,
)


def _collector_http_client(**kwargs: Any) -> httpx.AsyncClient:
    """Connect directly to the explicitly configured local/private target.

    The dedicated transport has no proxy endpoint. Its trust_env setting
    preserves HTTPX's verified SSL_CERT_FILE/SSL_CERT_DIR trust roots, while
    the client itself never mounts ambient routing proxies or follows redirects.
    """
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(proxy=None, trust_env=True),
        trust_env=False,
        follow_redirects=False,
        **kwargs,
    )


@dataclass
class CollectorState:
    """Durable collector state surviving restarts without duplicate logical events."""

    log_offsets: dict[str, int] = field(default_factory=dict)
    seen_event_ids: list[str] = field(default_factory=list)
    last_success_by_source: dict[str, str] = field(default_factory=dict)
    consecutive_failures: dict[str, int] = field(default_factory=dict)
    consecutive_high_load: int = 0
    poll_seq: int = 0
    max_seen_cache: int = 8192

    def next_poll_seq(self) -> int:
        self.poll_seq += 1
        return self.poll_seq

    def remember(self, event_id: str) -> bool:
        """Return True if event_id is new; False if already emitted before restart."""
        if event_id in self.seen_event_ids:
            return False
        self.seen_event_ids.append(event_id)
        if len(self.seen_event_ids) > self.max_seen_cache:
            self.seen_event_ids = self.seen_event_ids[-self.max_seen_cache :]
        return True

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        payload = {
            "log_offsets": self.log_offsets,
            "seen_event_ids": self.seen_event_ids[-self.max_seen_cache :],
            "last_success_by_source": self.last_success_by_source,
            "consecutive_failures": self.consecutive_failures,
            "consecutive_high_load": self.consecutive_high_load,
            "poll_seq": self.poll_seq,
        }
        tmp.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> CollectorState:
        if not path.is_file():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            log_offsets={str(k): int(v) for k, v in (raw.get("log_offsets") or {}).items()},
            seen_event_ids=[str(x) for x in (raw.get("seen_event_ids") or [])],
            last_success_by_source={str(k): str(v) for k, v in (raw.get("last_success_by_source") or {}).items()},
            consecutive_failures={str(k): int(v) for k, v in (raw.get("consecutive_failures") or {}).items()},
            consecutive_high_load=int(raw.get("consecutive_high_load") or 0),
            poll_seq=int(raw.get("poll_seq") or 0),
        )


def _stable_id(prefix: str, *parts: Any) -> str:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:20]
    return f"{prefix}-{h}"


def _bounded_ratio(val: float) -> float:
    return round(min(1.0, max(0.0, float(val))), 6)


def _read_proc_metrics(pids: list[int] | None = None) -> dict[str, float]:
    """Read genuine host/process CPU & RSS memory metrics on Linux /proc (read-only)."""
    rss_bytes = 0
    proc_count = 0
    load_ratio = 0.0
    if os.name == "posix":
        try:
            load1 = os.getloadavg()[0]
            load_ratio = _bounded_ratio(load1 / max(1, os.cpu_count() or 1))
        except OSError:
            load_ratio = 0.0
        target_pids = pids or [os.getpid()]
        for pid in target_pids:
            statm = Path(f"/proc/{pid}/statm")
            if statm.is_file():
                try:
                    pages = int(statm.read_text(encoding="utf-8").split()[1])
                    rss_bytes += pages * os.sysconf("SC_PAGE_SIZE")
                    proc_count += 1
                except (OSError, ValueError, IndexError):
                    continue
        mem_total = 1
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    mem_total = max(1, int(line.split()[1]) * 1024)
                    break
        mem_ratio = _bounded_ratio(rss_bytes / mem_total)
        return {"cpu_ratio": load_ratio, "memory_ratio": mem_ratio, "rss_bytes": float(rss_bytes), "procs": float(proc_count)}
    return {"cpu_ratio": 0.0, "memory_ratio": 0.0, "rss_bytes": 0.0, "procs": float(len(pids or [os.getpid()]))}


def _read_local_tcp_connections(ports: set[int]) -> dict[str, int]:
    """Count established/listening loopback TCP sockets for target ports via /proc/net/tcp."""
    if os.name != "posix":
        return {"established": 0, "listen": 0}
    est = 0
    listen = 0
    tcp_path = Path("/proc/net/tcp")
    if not tcp_path.is_file():
        return {"established": 0, "listen": 0}
    try:
        for line in tcp_path.read_text(encoding="utf-8").splitlines()[1:]:
            cols = line.split()
            if len(cols) < 4:
                continue
            local_port = int(cols[1].split(":")[1], 16)
            remote_port = int(cols[2].split(":")[1], 16)
            state = cols[3]
            if local_port in ports or remote_port in ports:
                if state == "01":
                    est += 1
                elif state == "0A":
                    listen += 1
    except (OSError, ValueError):
        pass
    return {"established": est, "listen": listen}


async def collect_airflow_api_observations(
    base_url: str,
    *,
    tenant: str,
    source: str,
    state: CollectorState,
    auth: tuple[str, str] | None = None,
    timeout_s: float = 4.0,
    max_retries: int = 2,
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Query a real running Apache Airflow REST API and emit normalized SecurityEventV2 records."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    events: list[SecurityEventV2] = []
    snapshot: dict[str, Any] = {
        "target": "airflow-api",
        "collected_at": ts.isoformat(),
        "reachable": False,
        "api_latency_ms": None,
        "scheduler_status": "unknown",
        "metadatabase_status": "unknown",
        "dag_processor_status": "unknown",
        "queued_tasks": 0,
        "running_tasks": 0,
        "failed_runs": 0,
        "success_runs": 0,
        "task_durations_s": [],
    }

    last_err: str | None = None
    health_data: dict[str, Any] | None = None
    health_ms = 0.0
    async with _collector_http_client(base_url=base_url.rstrip("/"), auth=auth, timeout=timeout_s) as client:
        for attempt in range(max_retries + 1):
            t0 = time.perf_counter()
            try:
                r = await client.get("/health")
                health_ms = (time.perf_counter() - t0) * 1000.0
                if r.status_code == 200:
                    health_data = r.json()
                    snapshot["reachable"] = True
                    snapshot["api_latency_ms"] = round(health_ms, 2)
                    break
                last_err = f"http_{r.status_code}"
            except Exception as exc:  # noqa: BLE001
                health_ms = (time.perf_counter() - t0) * 1000.0
                last_err = type(exc).__name__
            if attempt < max_retries:
                await asyncio.sleep(0.15 * (2**attempt))

        if health_data is None:
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            ev_id = _stable_id("af-down", ts.isoformat(), last_err)
            if state.remember(ev_id):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_id,
                    asset="airflow-api", kind="metric", observed=ts,
                    action="degradation", outcome="failure",
                    latency_ms=round(health_ms, 2), error_rate=1.0,
                ))
            snapshot["error"] = last_err
            return events, snapshot

        state.consecutive_failures[source] = 0
        state.last_success_by_source[source] = ts.isoformat()

        meta_st = str((health_data.get("metadatabase") or {}).get("status", "unknown")).lower()
        sched_st = str((health_data.get("scheduler") or {}).get("status", "unknown")).lower()
        dagp_st = str((health_data.get("dag_processor") or {}).get("status", "unknown")).lower()
        snapshot["metadatabase_status"] = meta_st
        snapshot["scheduler_status"] = sched_st
        snapshot["dag_processor_status"] = dagp_st

        # API health & latency observation
        api_ev_id = _stable_id("af-api", ts.isoformat(), round(health_ms, 1), meta_st, sched_st)
        if state.remember(api_ev_id):
            events.append(SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=api_ev_id,
                asset="airflow-api", kind="metric", observed=ts,
                action="degradation" if health_ms > 1500.0 or meta_st != "healthy" else "recovery",
                outcome="failure" if meta_st != "healthy" else "success",
                latency_ms=round(health_ms, 2),
                error_rate=1.0 if meta_st != "healthy" else 0.0,
            ))

        # Scheduler component health observation
        sched_ev_id = _stable_id("af-sched", ts.isoformat(), sched_st)
        if state.remember(sched_ev_id):
            events.append(SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=sched_ev_id,
                asset="airflow-scheduler", kind="metric", observed=ts,
                action="degradation" if sched_st != "healthy" else "recovery",
                outcome="failure" if sched_st != "healthy" else "success",
                error_rate=1.0 if sched_st != "healthy" else 0.0,
            ))

        # Metadata DB health observation from Airflow perspective
        if meta_st != "healthy":
            db_ev_id = _stable_id("af-meta", ts.isoformat(), meta_st)
            if state.remember(db_ev_id):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=db_ev_id,
                    asset="airflow-postgres", kind="metric", observed=ts,
                    action="degradation", outcome="failure", error_rate=1.0,
                ))

        # Pools -> real queue depth & running task slots
        try:
            r_pools = await client.get("/api/v1/pools")
            if r_pools.status_code == 200:
                pools = r_pools.json().get("pools") or []
                queued = sum(int(p.get("queued_slots") or 0) for p in pools)
                running = sum(int(p.get("running_slots") or 0) for p in pools)
                open_slots = sum(int(p.get("open_slots") or 0) for p in pools)
                snapshot["queued_tasks"] = queued
                snapshot["running_tasks"] = running
                snapshot["open_slots"] = open_slots
                pool_ev_id = _stable_id("af-pool", ts.isoformat(), queued, running)
                if state.remember(pool_ev_id):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=pool_ev_id,
                        asset="airflow-worker", kind="metric", observed=ts,
                        action="saturation" if queued >= 4 else "recovery",
                        outcome="success",
                        queue_depth=queued,
                    ))
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")

        # Recent DAG runs -> real workflow outcomes & task execution durations
        try:
            r_runs = await client.get("/api/v1/dags/~/dagRuns", params={"limit": 30, "order_by": "-execution_date"})
            if r_runs.status_code == 200:
                runs = r_runs.json().get("dag_runs") or []
                failed = sum(1 for dr in runs if dr.get("state") == "failed")
                succ = sum(1 for dr in runs if dr.get("state") == "success")
                snapshot["failed_runs"] = failed
                snapshot["success_runs"] = succ
                durations: list[float] = []
                for dr in runs[:15]:
                    st_str, en_str = dr.get("start_date"), dr.get("end_date")
                    if st_str and en_str:
                        try:
                            d_s = (datetime.fromisoformat(en_str)
                                   - datetime.fromisoformat(st_str)).total_seconds()
                            if d_s >= 0:
                                durations.append(round(d_s, 3))
                        except ValueError:
                            pass
                    dr_state = str(dr.get("state") or "unknown").lower()
                    run_id = str(dr.get("dag_run_id") or "")
                    dag_id = str(dr.get("dag_id") or "")
                    if dr_state in ("failed", "success"):
                        ev_id = _stable_id("af-run", dag_id, run_id, dr_state)
                        if state.remember(ev_id):
                            events.append(SecurityEventV2(
                                version=2, tenant=tenant, source=source, event_id=ev_id,
                                asset="airflow-worker", kind="metric", observed=ts,
                                action="degradation" if dr_state == "failed" else "recovery",
                                outcome="failure" if dr_state == "failed" else "success",
                                latency_ms=round(durations[-1] * 1000.0, 2) if durations else None,
                                error_rate=1.0 if dr_state == "failed" else 0.0,
                            ))
                            # Inspect task instances for newly completed runs to observe genuine retries (try_number > 1)
                            try:
                                r_ti = await client.get(f"/api/v1/dags/{dag_id}/dagRuns/{run_id}/taskInstances")
                                if r_ti.status_code == 200:
                                    for ti in r_ti.json().get("task_instances") or []:
                                        if int(ti.get("try_number") or 1) > 1:
                                            snapshot["retried_tasks"] = int(snapshot.get("retried_tasks", 0)) + 1
                                            retry_id = _stable_id("af-retry", dag_id, run_id, ti.get("task_id"), ti.get("try_number"))
                                            if state.remember(retry_id):
                                                events.append(SecurityEventV2(
                                                    version=2, tenant=tenant, source=source, event_id=retry_id,
                                                    asset="airflow-worker", kind="metric", observed=ts,
                                                    action="recovery" if str(ti.get("state")) == "success" else "degradation",
                                                    outcome="success" if str(ti.get("state")) == "success" else "failure",
                                                    queue_depth=int(ti.get("try_number") or 1),
                                                ))
                            except Exception:  # noqa: BLE001
                                logging.getLogger(__name__).debug("Optional telemetry observation unavailable")
                snapshot["task_durations_s"] = durations
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")

    return events, snapshot


async def collect_prometheus_server_observations(
    base_url: str,
    *,
    tenant: str,
    source: str,
    state: CollectorState,
    server_asset: str = "prometheus-server",
    now: datetime | None = None,
    timeout_s: float = 5.0,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Poll real Prometheus HTTP API (/-/healthy, /api/v1/targets, /api/v1/query) read-only."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    events: list[SecurityEventV2] = []
    snapshot: dict[str, Any] = {
        "reachable": False,
        "api_latency_ms": None,
        "targets_up": 0,
        "targets_down": 0,
        "down_jobs": [],
        "tsdb_head_series": None,
        "query_latency_ms": None,
    }
    async with _collector_http_client(base_url=base_url, timeout=timeout_s) as client:
        t0 = time.perf_counter()
        try:
            r_health = await client.get("/-/healthy")
            health_ms = (time.perf_counter() - t0) * 1000.0
            snapshot["api_latency_ms"] = round(health_ms, 2)
            if r_health.status_code != 200:
                raise httpx.HTTPStatusError("unhealthy", request=r_health.request, response=r_health)
            snapshot["reachable"] = True
            state.consecutive_failures[source] = 0
            state.last_success_by_source[source] = ts.isoformat()
        except Exception as exc:  # noqa: BLE001
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            snapshot["error"] = type(exc).__name__
            ev_id = _stable_id("prom-srv-down", ts.isoformat(), snapshot["error"])
            if state.remember(ev_id):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_id,
                    asset=server_asset, kind="metric", observed=ts,
                    action="degradation", outcome="failure", error_rate=1.0,
                ))
            return events, snapshot

        # Server health metric
        srv_ev_id = _stable_id("prom-srv-ok", ts.isoformat(), round(health_ms, 1))
        if state.remember(srv_ev_id):
            events.append(SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=srv_ev_id,
                asset=server_asset, kind="metric", observed=ts,
                action="degradation" if health_ms > 1500.0 else "recovery",
                outcome="failure" if health_ms > 1500.0 else "success",
                latency_ms=round(health_ms, 2),
                error_rate=0.0,
            ))

        # Active scrape targets -> real target availability per job asset
        try:
            r_t = await client.get("/api/v1/targets")
            if r_t.status_code == 200:
                active = ((r_t.json().get("data") or {}).get("activeTargets") or [])
                down_jobs: list[str] = []
                up_cnt = 0
                for tgt in active:
                    labels = tgt.get("labels") or {}
                    job = str(labels.get("job") or "unknown-target").replace("_", "-")
                    health = str(tgt.get("health") or "unknown").lower()
                    if job == "prometheus":
                        continue
                    is_up = health == "up"
                    if is_up:
                        up_cnt += 1
                    else:
                        down_jobs.append(job)
                    t_ev_id = _stable_id("prom-tgt", ts.isoformat(), job, health, tgt.get("lastError", "")[:40])
                    if state.remember(t_ev_id):
                        events.append(SecurityEventV2(
                            version=2, tenant=tenant, source=source, event_id=t_ev_id,
                            asset=job, kind="metric", observed=ts,
                            action="recovery" if is_up else "degradation",
                            outcome="success" if is_up else "failure",
                            error_rate=0.0 if is_up else 1.0,
                        ))
                snapshot["targets_up"] = up_cnt
                snapshot["targets_down"] = len(down_jobs)
                snapshot["down_jobs"] = sorted(set(down_jobs))
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")

        # Real PromQL query for TSDB head series & query latency
        try:
            q0 = time.perf_counter()
            r_q = await client.get("/api/v1/query", params={"query": "prometheus_tsdb_head_series"})
            snapshot["query_latency_ms"] = round((time.perf_counter() - q0) * 1000.0, 2)
            if r_q.status_code == 200:
                res_list = ((r_q.json().get("data") or {}).get("result") or [])
                if res_list and len(res_list[0].get("value") or []) >= 2:
                    snapshot["tsdb_head_series"] = float(res_list[0]["value"][1])
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")

    return events, snapshot


async def collect_postgres_observations(
    dsn: str,
    *,
    tenant: str,
    source: str,
    state: CollectorState,
    asset: str = "airflow-postgres",
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Collect read-only PostgreSQL activity, latency, and transaction health."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    t0 = time.perf_counter()
    snap: dict[str, Any] = {"target": asset, "reachable": False, "query_latency_ms": None}
    try:
        conn = await asyncpg.connect(dsn, timeout=3)
    except Exception as exc:  # noqa: BLE001
        lat_ms = (time.perf_counter() - t0) * 1000.0
        state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
        ev_id = _stable_id("pg-down", asset, pseq, ts.isoformat(), type(exc).__name__)
        events = []
        if state.remember(ev_id):
            events.append(SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=ev_id,
                asset=asset, kind="metric", observed=ts,
                action="degradation", outcome="failure",
                latency_ms=round(lat_ms, 2), error_rate=1.0,
            ))
        snap["error"] = type(exc).__name__
        return events, snap

    try:
        row = await conn.fetchrow("""
            SELECT
                (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS total_conns,
                (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'active') AS active_conns,
                (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock') AS lock_waits,
                (SELECT xact_rollback FROM pg_stat_database WHERE datname = current_database()) AS rollbacks,
                (SELECT pg_database_size(current_database())) AS db_bytes
        """)
        lat_ms = (time.perf_counter() - t0) * 1000.0
        state.consecutive_failures[source] = 0
        state.last_success_by_source[source] = ts.isoformat()
        snap.update({
            "reachable": True,
            "query_latency_ms": round(lat_ms, 2),
            "total_conns": int(row["total_conns"]),
            "active_conns": int(row["active_conns"]),
            "lock_waits": int(row["lock_waits"]),
            "rollbacks": int(row["rollbacks"]),
            "db_bytes": int(row["db_bytes"]),
        })
        ev_id = _stable_id("pg-stat", asset, pseq, ts.isoformat(), snap["total_conns"], snap["lock_waits"])
        events: list[SecurityEventV2] = []
        if state.remember(ev_id):
            degraded = snap["lock_waits"] > 0 or lat_ms > 500.0
            events.append(SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=ev_id,
                asset=asset, kind="metric", observed=ts,
                action="degradation" if degraded else "recovery",
                outcome="failure" if degraded else "success",
                connections=snap["total_conns"],
                latency_ms=round(lat_ms, 2),
                queue_depth=snap["lock_waits"],
            ))
        return events, snap
    finally:
        await conn.close(timeout=2)


def collect_log_file_observations(
    log_files: dict[str, Path],
    *,
    tenant: str,
    source: str,
    state: CollectorState,
    now: datetime | None = None,
    max_lines_per_file: int = 200,
) -> tuple[list[SecurityEventV2], dict[str, int]]:
    """Incrementally tail real application logs using durable byte offsets (survives restarts)."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    events: list[SecurityEventV2] = []
    counts = {"errors": 0, "retries": 0, "config_changes": 0, "lines_scanned": 0}
    polled_any = False
    for asset, path in log_files.items():
        if not path.is_file():
            continue
        polled_any = True
        key = str(path.resolve())
        size = path.stat().st_size
        offset = state.log_offsets.get(key, 0)
        if offset > size:
            # File was rotated/truncated -> reset safely to 0
            offset = 0
        with path.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read(1024 * 1024)
            new_offset = fh.tell()
        state.log_offsets[key] = new_offset
        if not chunk:
            continue
        # Scan all lines in the bounded 256 KiB chunk so busy HTTP access logs never hide
        # genuine errors or config changes at the tail of the chunk; cap emitted events per poll.
        lines = chunk.decode("utf-8", errors="replace").splitlines()
        counts["lines_scanned"] += len(lines)
        emitted_for_file = 0
        for idx, line in enumerate(lines):
            if emitted_for_file >= max_lines_per_file:
                break
            if _LOG_RETRY_RE.search(line):
                counts["retries"] += 1
                ev_id = _stable_id("log-retry", key, offset, idx, line[:80])
                if state.remember(ev_id):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_id,
                        asset=asset, kind="log", observed=ts,
                        action="audit", outcome="unknown",
                    ))
                    emitted_for_file += 1
            elif _LOG_ERROR_RE.search(line):
                counts["errors"] += 1
                ev_id = _stable_id("log-err", key, offset, idx, line[:80])
                if state.remember(ev_id):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_id,
                        asset=asset, kind="log", observed=ts,
                        action="error", outcome="failure",
                    ))
                    emitted_for_file += 1
            elif _LOG_CONFIG_RE.search(line):
                counts["config_changes"] += 1
                ev_id = _stable_id("log-cfg", key, offset, idx, line[:80])
                if state.remember(ev_id):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_id,
                        asset=asset, kind="log", observed=ts,
                        action="config_change", outcome="success",
                        change_id=_stable_id("chg", key, offset, idx),
                    ))
                    emitted_for_file += 1
    if polled_any:
        state.last_success_by_source[source] = ts.isoformat()
    return events, counts


def collect_host_and_network_observations(
    *,
    tenant: str,
    metric_source: str,
    net_source: str,
    state: CollectorState,
    pids: list[int] | None = None,
    ports: set[int] | None = None,
    peer_asset: str | None = None,
    metric_asset: str = "airflow-scheduler",
    net_asset: str = "airflow-api",
    salt: bytes = b"opsblaze-local-net-salt",
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], list[SecurityEventV2], dict[str, Any]]:
    """Collect real process CPU/memory and local loopback TCP connection metadata."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    proc = _read_proc_metrics(pids)
    tcp = _read_local_tcp_connections(ports or {8080, 5432})
    m_events: list[SecurityEventV2] = []
    n_events: list[SecurityEventV2] = []

    # Require sustained high CPU load across >=2 consecutive polls (or critical memory >= 0.92)
    # so transient single-sample loadavg spikes during benign concurrent task bursts do not false-alarm.
    if proc["cpu_ratio"] >= 0.95:
        state.consecutive_high_load += 1
    else:
        state.consecutive_high_load = 0
    is_saturated = state.consecutive_high_load >= 2 or proc["memory_ratio"] >= 0.92

    m_id = _stable_id("host-m", pseq, ts.isoformat(), proc["cpu_ratio"], proc["memory_ratio"], is_saturated)
    if state.remember(m_id):
        m_events.append(SecurityEventV2(
            version=2, tenant=tenant, source=metric_source, event_id=m_id,
            asset=metric_asset, kind="metric", observed=ts,
            action="saturation" if is_saturated else "recovery",
            outcome="success",
            cpu_ratio=proc["cpu_ratio"],
            memory_ratio=proc["memory_ratio"],
        ))

    n_id = _stable_id("host-net", pseq, ts.isoformat(), tcp["established"], tcp["listen"])
    if state.remember(n_id):
        peer_id = peer_asset or pseudonymize("127.0.0.1:postgres", salt, prefix="peer")
        n_events.append(SecurityEventV2(
            version=2, tenant=tenant, source=net_source, event_id=n_id,
            asset=net_asset, kind="network", observed=ts,
            action="flow", outcome="success" if tcp["listen"] > 0 else "unknown",
            peer=peer_id,
            connections=max(1, tcp["established"] + tcp["listen"]),
            bytes_sent=0,
            protocol="tcp",
        ))
    state.last_success_by_source[metric_source] = ts.isoformat()
    state.last_success_by_source[net_source] = ts.isoformat()
    return m_events, n_events, {"proc": proc, "tcp": tcp}


class LocalOTLPMetricsReceiver:
    """Minimal read-only HTTP/JSON OTLP /v1/metrics receiver for real Airflow OpenTelemetry export."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self.received_batches: int = 0
        self.metric_names: set[str] = set()
        self.last_received_at: datetime | None = None

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            headers = header_bytes.decode("latin1", errors="replace").splitlines()
            content_length = 0
            for line in headers[1:]:
                if line.lower().startswith("content-length:"):
                    content_length = min(2 * 1024 * 1024, max(0, int(line.split(":", 1)[1].strip())))
            body = await asyncio.wait_for(reader.readexactly(content_length), timeout=2.0) if content_length else b""
            self.received_batches += 1
            self.last_received_at = datetime.now(UTC)
            try:
                parsed = json.loads(body.decode("utf-8"))
                for rm in parsed.get("resourceMetrics") or []:
                    for sm in rm.get("scopeMetrics") or []:
                        for m in sm.get("metrics") or []:
                            name = m.get("name")
                            if isinstance(name, str):
                                self.metric_names.add(name)
            except (ValueError, UnicodeDecodeError):
                # Protobuf OTLP payloads still prove genuine live OTel export connectivity.
                pass
            resp = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
            writer.write(resp)
            await writer.drain()
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).debug("Optional telemetry observation unavailable")


def collector_freshness_report(
    state: CollectorState,
    expected_sources: list[str],
    *,
    now: datetime,
    stale_after_seconds: int = 120,
) -> dict[str, Any]:
    """Report explicit telemetry freshness and missing/unavailable sources."""
    per_source: dict[str, dict[str, Any]] = {}
    missing_or_stale: list[str] = []
    for src in expected_sources:
        last_iso = state.last_success_by_source.get(src)
        fails = state.consecutive_failures.get(src, 0)
        if last_iso is None:
            per_source[src] = {"status": "MISSING", "age_seconds": None, "consecutive_failures": fails}
            missing_or_stale.append(src)
            continue
        age = (now - datetime.fromisoformat(last_iso)).total_seconds()
        st = "STALE" if age > stale_after_seconds or fails >= 2 else "FRESH"
        if st != "FRESH":
            missing_or_stale.append(src)
        per_source[src] = {"status": st, "age_seconds": round(max(0.0, age), 2), "consecutive_failures": fails}
    return {
        "as_of": now.isoformat(),
        "stale_after_seconds": stale_after_seconds,
        "all_fresh": not missing_or_stale,
        "missing_or_stale_sources": missing_or_stale,
        "sources": per_source,
    }


async def sign_and_ingest_events(
    conn,
    *,
    tenant: str,
    source: str,
    events: list[SecurityEventV2],
    private_key: Ed25519PrivateKey,
    metrics: IngestMetrics | None = None,
) -> dict[str, Any] | None:
    """Sign normalized SecurityEventV2 records and persist atomically into PostgreSQL titan_ingest."""
    if not events:
        return None
    raw = sign_events_batch(events, private_key)
    return await ingest_with_receipt(conn, tenant, source, raw, metrics=metrics)


async def collect_gitea_observations(
    base_url: str,
    *,
    tenant: str,
    source: str,
    state: CollectorState,
    asset: str = "gitea-server",
    db_asset: str = "gitea-postgres",
    webhook_url: str | None = None,
    webhook_asset: str = "gitea-webhook-relay",
    timeout_s: float = 4.0,
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Collect read-only HTTP health, API latency, DB check & optional webhook relay status from Gitea."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    events: list[SecurityEventV2] = []
    snap: dict[str, Any] = {
        "target": asset, "reachable": False, "api_latency_ms": None,
        "db_healthy": None, "version": None, "webhook_healthy": None,
    }
    async with _collector_http_client(base_url=base_url.rstrip("/"), timeout=timeout_s) as client:
        t0 = time.perf_counter()
        try:
            r_h = await client.get("/api/healthz")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            snap["api_latency_ms"] = round(lat_ms, 2)
            body = r_h.json() if r_h.headers.get("content-type", "").startswith("application/json") else {}
            status_str = str(body.get("status", "")).lower()
            db_checks = ((body.get("checks") or {}).get("database:ping") or [])
            db_ok = (r_h.status_code == 200) and all(str(c.get("status", "pass")).lower() == "pass" for c in db_checks)
            snap["reachable"] = True
            snap["db_healthy"] = db_ok
            state.consecutive_failures[source] = 0
            state.last_success_by_source[source] = ts.isoformat()

            if r_h.status_code != 200 and not db_ok and db_checks:
                # Gitea explicitly reports DB ping failure -> attribute degradation to DB dependency
                ev_db = _stable_id("gt-db-fail", pseq, ts.isoformat(), r_h.status_code)
                if state.remember(ev_db):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_db,
                        asset=db_asset, kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(lat_ms, 2), error_rate=1.0,
                    ))
            app_degraded = (r_h.status_code >= 500 and (db_ok or not db_checks)) or lat_ms > 2000.0 or status_str == "fail"
            ev_app = _stable_id("gt-api", pseq, ts.isoformat(), r_h.status_code, round(lat_ms, 1), db_ok)
            if state.remember(ev_app):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_app,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation" if app_degraded else "recovery",
                    outcome="failure" if app_degraded else "success",
                    latency_ms=round(lat_ms, 2),
                    error_rate=1.0 if app_degraded else 0.0,
                ))
            try:
                r_v = await client.get("/api/v1/version")
                if r_v.status_code == 200:
                    snap["version"] = (r_v.json() or {}).get("version")
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).debug("Optional telemetry observation unavailable")
        except Exception as exc:  # noqa: BLE001
            lat_ms = (time.perf_counter() - t0) * 1000.0
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            snap["error"] = type(exc).__name__
            ev_down = _stable_id("gt-down", pseq, ts.isoformat(), type(exc).__name__)
            if state.remember(ev_down):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_down,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation", outcome="failure",
                    latency_ms=round(lat_ms, 2), error_rate=1.0,
                ))
    if webhook_url:
        async with _collector_http_client(timeout=2.5) as wc:
            w0 = time.perf_counter()
            try:
                rw = await wc.get(webhook_url)
                w_ms = (time.perf_counter() - w0) * 1000.0
                w_ok = rw.status_code < 500
                snap["webhook_healthy"] = w_ok
                ev_w = _stable_id("gt-wh", pseq, ts.isoformat(), rw.status_code, round(w_ms, 1))
                if state.remember(ev_w):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_w,
                        asset=webhook_asset, kind="metric", observed=ts,
                        action="recovery" if w_ok else "degradation",
                        outcome="success" if w_ok else "failure",
                        latency_ms=round(w_ms, 2), error_rate=0.0 if w_ok else 1.0,
                    ))
            except Exception as exc:  # noqa: BLE001
                w_ms = (time.perf_counter() - w0) * 1000.0
                snap["webhook_healthy"] = False
                ev_w = _stable_id("gt-wh-down", pseq, ts.isoformat(), type(exc).__name__)
                if state.remember(ev_w):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_w,
                        asset=webhook_asset, kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(w_ms, 2), error_rate=1.0,
                    ))
    return events, snap


async def collect_grafana_observations(
    base_url: str,
    *,
    tenant: str,
    source: str,
    state: CollectorState,
    auth: tuple[str, str] | None = None,
    datasource_uids: dict[str, str] | None = None,
    asset: str = "grafana-server",
    db_asset: str = "grafana-postgres",
    timeout_s: float = 4.0,
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Collect read-only Grafana /api/health, dashboard query latency & datasource health."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    events: list[SecurityEventV2] = []
    snap: dict[str, Any] = {
        "target": asset, "reachable": False, "api_latency_ms": None,
        "database_status": None, "datasources": {}, "version": None,
    }
    async with _collector_http_client(base_url=base_url.rstrip("/"), auth=auth, timeout=timeout_s) as client:
        t0 = time.perf_counter()
        try:
            rh = await client.get("/api/health")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            snap["api_latency_ms"] = round(lat_ms, 2)
            body = rh.json() if rh.status_code == 200 else {}
            db_st = str(body.get("database", "unknown")).lower()
            snap["reachable"] = rh.status_code == 200
            snap["version"] = body.get("version")
            # Grafana v12+/v13 /api/health can report cached database="ok" after PG stops;
            # verify live DB-backed control-plane liveness via lightweight read-only GET /api/org.
            if rh.status_code == 200 and db_st == "ok" and auth is not None:
                try:
                    r_org = await client.get("/api/org")
                    snap["org_status_code"] = r_org.status_code
                    if r_org.status_code != 200:
                        db_st = "failing"
                except Exception as org_exc:  # noqa: BLE001
                    snap["org_error"] = type(org_exc).__name__
                    db_st = "failing"
            snap["database_status"] = db_st
            state.consecutive_failures[source] = 0
            state.last_success_by_source[source] = ts.isoformat()

            if db_st != "ok":
                ev_db = _stable_id("gf-db", pseq, ts.isoformat(), db_st)
                if state.remember(ev_db):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_db,
                        asset=db_asset, kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(lat_ms, 2), error_rate=1.0,
                    ))
            ev_app = _stable_id("gf-api", pseq, ts.isoformat(), rh.status_code, db_st, round(lat_ms, 1))
            app_bad = rh.status_code >= 500 or db_st != "ok" or lat_ms > 2000.0
            if state.remember(ev_app):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_app,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation" if app_bad else "recovery",
                    outcome="failure" if app_bad else "success",
                    latency_ms=round(lat_ms, 2), error_rate=1.0 if app_bad else 0.0,
                ))
            if db_st != "ok" or rh.status_code >= 500:
                snap["datasources_skipped_reason"] = "server_or_database_unhealthy"
            else:
                for ds_asset, uid in (datasource_uids or {}).items():
                    d0 = time.perf_counter()
                    try:
                        rd = await client.get(f"/api/datasources/uid/{uid}/health")
                        d_ms = (time.perf_counter() - d0) * 1000.0
                        d_body = rd.json() if rd.headers.get("content-type", "").startswith("application/json") else {}
                        d_ok = rd.status_code == 200 and str(d_body.get("status", "")).upper() == "OK"
                        snap["datasources"][ds_asset] = {"ok": d_ok, "status_code": rd.status_code, "latency_ms": round(d_ms, 2)}
                        ev_d = _stable_id("gf-ds", ds_asset, pseq, ts.isoformat(), d_ok, rd.status_code)
                        if state.remember(ev_d):
                            events.append(SecurityEventV2(
                                version=2, tenant=tenant, source=source, event_id=ev_d,
                                asset=ds_asset, kind="metric", observed=ts,
                                action="recovery" if d_ok else "degradation",
                                outcome="success" if d_ok else "failure",
                                latency_ms=round(d_ms, 2), error_rate=0.0 if d_ok else 1.0,
                            ))
                    except Exception as exc:  # noqa: BLE001
                        d_ms = (time.perf_counter() - d0) * 1000.0
                        snap["datasources"][ds_asset] = {"ok": False, "error": type(exc).__name__}
                        ev_d = _stable_id("gf-ds-err", ds_asset, pseq, ts.isoformat(), type(exc).__name__)
                        if state.remember(ev_d):
                            events.append(SecurityEventV2(
                                version=2, tenant=tenant, source=source, event_id=ev_d,
                                asset=ds_asset, kind="metric", observed=ts,
                                action="degradation", outcome="failure",
                                latency_ms=round(d_ms, 2), error_rate=1.0,
                            ))
        except Exception as exc:  # noqa: BLE001
            lat_ms = (time.perf_counter() - t0) * 1000.0
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            snap["error"] = type(exc).__name__
            ev_down = _stable_id("gf-down", pseq, ts.isoformat(), type(exc).__name__)
            if state.remember(ev_down):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_down,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation", outcome="failure",
                    latency_ms=round(lat_ms, 2), error_rate=1.0,
                ))
    return events, snap


async def collect_keycloak_observations(
    base_url: str,
    mgmt_url: str,
    *,
    realm: str,
    tenant: str,
    source: str,
    state: CollectorState,
    asset: str = "keycloak-server",
    db_asset: str = "keycloak-postgres",
    timeout_s: float = 4.0,
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Collect read-only Keycloak management /health/ready, OIDC discovery & JWKS health."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    events: list[SecurityEventV2] = []
    snap: dict[str, Any] = {
        "target": asset, "reachable": False, "ready": False,
        "oidc_latency_ms": None, "jwks_keys": 0,
    }
    async with _collector_http_client(timeout=timeout_s) as client:
        t0 = time.perf_counter()
        try:
            rh = await client.get(f"{mgmt_url.rstrip('/')}/health/ready")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            body = rh.json() if rh.headers.get("content-type", "").startswith("application/json") else {}
            ready = rh.status_code == 200 and str(body.get("status", "")).upper() == "UP"
            checks = body.get("checks") or []
            db_failed = any(
                "database" in str(c.get("name", "")).lower() and str(c.get("status", "")).upper() != "UP"
                for c in checks
            )
            snap["reachable"] = True
            snap["ready"] = ready
            state.consecutive_failures[source] = 0
            state.last_success_by_source[source] = ts.isoformat()
            if db_failed:
                ev_db = _stable_id("kc-db-down", pseq, ts.isoformat())
                if state.remember(ev_db):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_db,
                        asset=db_asset, kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(lat_ms, 2), error_rate=1.0,
                    ))
            o0 = time.perf_counter()
            r_oidc = await client.get(f"{base_url.rstrip('/')}/realms/{realm}/.well-known/openid-configuration")
            o_ms = (time.perf_counter() - o0) * 1000.0
            snap["oidc_latency_ms"] = round(o_ms, 2)
            oidc_ok = r_oidc.status_code == 200 and "issuer" in (r_oidc.json() or {})
            if oidc_ok:
                r_jwks = await client.get(f"{base_url.rstrip('/')}/realms/{realm}/protocol/openid-connect/certs")
                if r_jwks.status_code == 200:
                    snap["jwks_keys"] = len((r_jwks.json() or {}).get("keys") or [])
            app_bad = (not ready and not db_failed) or (not oidc_ok and not db_failed) or o_ms > 2000.0
            ev_app = _stable_id("kc-api", pseq, ts.isoformat(), ready, oidc_ok, round(o_ms, 1))
            if state.remember(ev_app):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_app,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation" if app_bad else "recovery",
                    outcome="failure" if app_bad else "success",
                    latency_ms=round(o_ms, 2), error_rate=1.0 if app_bad else 0.0,
                ))
        except Exception as exc:  # noqa: BLE001
            lat_ms = (time.perf_counter() - t0) * 1000.0
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            snap["error"] = type(exc).__name__
            ev_down = _stable_id("kc-down", pseq, ts.isoformat(), type(exc).__name__)
            if state.remember(ev_down):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_down,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation", outcome="failure",
                    latency_ms=round(lat_ms, 2), error_rate=1.0,
                ))
    return events, snap


async def collect_opensearch_observations(
    base_url: str,
    *,
    tenant: str,
    source: str,
    state: CollectorState,
    asset: str = "opensearch-node",
    storage_asset: str = "opensearch-storage",
    timeout_s: float = 4.0,
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Collect read-only OpenSearch /_cluster/health and /_nodes/stats/jvm,fs,indices."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    events: list[SecurityEventV2] = []
    snap: dict[str, Any] = {
        "target": asset, "reachable": False, "cluster_status": None,
        "api_latency_ms": None, "jvm_heap_pct": None, "fs_used_ratio": None,
        "unassigned_shards": 0, "doc_count": 0,
    }
    async with _collector_http_client(base_url=base_url.rstrip("/"), timeout=timeout_s) as client:
        t0 = time.perf_counter()
        try:
            rh = await client.get("/_cluster/health")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            snap["api_latency_ms"] = round(lat_ms, 2)
            body = rh.json() if rh.status_code == 200 else {}
            st = str(body.get("status", "unknown")).lower()
            snap["reachable"] = rh.status_code == 200
            snap["cluster_status"] = st
            snap["unassigned_shards"] = int(body.get("unassigned_shards", 0))
            state.consecutive_failures[source] = 0
            state.last_success_by_source[source] = ts.isoformat()

            rs = await client.get("/_nodes/stats/jvm,fs,indices")
            if rs.status_code == 200:
                nodes = (rs.json().get("nodes") or {}).values()
                for nd in nodes:
                    snap["jvm_heap_pct"] = float(((nd.get("jvm") or {}).get("mem") or {}).get("heap_used_percent", 0))
                    fs_tot = ((nd.get("fs") or {}).get("total") or {})
                    total_b = max(1, int(fs_tot.get("total_in_bytes", 1)))
                    avail_b = int(fs_tot.get("available_in_bytes", total_b))
                    snap["fs_used_ratio"] = round(1.0 - (avail_b / total_b), 4)
                    snap["doc_count"] = int(((nd.get("indices") or {}).get("docs") or {}).get("count", 0))
                    break
            node_bad = st == "red" or rh.status_code >= 500 or lat_ms > 2500.0
            jvm_sat = (snap["jvm_heap_pct"] or 0.0) >= 92.0
            ev_nd = _stable_id("os-node", pseq, ts.isoformat(), st, round(lat_ms, 1), jvm_sat)
            if state.remember(ev_nd):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_nd,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation" if node_bad else ("saturation" if jvm_sat else "recovery"),
                    outcome="failure" if node_bad else "success",
                    latency_ms=round(lat_ms, 2),
                    error_rate=1.0 if node_bad else 0.0,
                    memory_ratio=_bounded_ratio((snap["jvm_heap_pct"] or 0.0) / 100.0),
                ))
            fs_bad = (snap["fs_used_ratio"] or 0.0) >= 0.92
            ev_fs = _stable_id("os-fs", pseq, ts.isoformat(), fs_bad, snap["fs_used_ratio"])
            if state.remember(ev_fs):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_fs,
                    asset=storage_asset, kind="metric", observed=ts,
                    action="saturation" if fs_bad else "recovery",
                    outcome="failure" if fs_bad else "success",
                    memory_ratio=_bounded_ratio(snap["fs_used_ratio"] or 0.0),
                ))
        except Exception as exc:  # noqa: BLE001
            lat_ms = (time.perf_counter() - t0) * 1000.0
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            snap["error"] = type(exc).__name__
            ev_down = _stable_id("os-down", pseq, ts.isoformat(), type(exc).__name__)
            if state.remember(ev_down):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_down,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation", outcome="failure",
                    latency_ms=round(lat_ms, 2), error_rate=1.0,
                ))
    return events, snap


async def collect_dapr_observations(
    sidecars: dict[str, str],
    *,
    invoke_probe: tuple[str, str, str] | None = None,
    state_probe: tuple[str, str, str, str] | None = None,
    tenant: str,
    source: str,
    trace_source: str | None = None,
    state: CollectorState,
    timeout_s: float = 3.5,
    now: datetime | None = None,
) -> tuple[list[SecurityEventV2], dict[str, Any]]:
    """Collect read-only Dapr sidecar /v1.0/healthz, service-invocation traces & state-store health."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    tr_src = trace_source or source
    events: list[SecurityEventV2] = []
    snap: dict[str, Any] = {"sidecars": {}, "invoke_probe": None, "state_probe": None}
    any_ok = False
    sidecar_ok_by_url: dict[str, bool] = {}
    async with _collector_http_client(timeout=timeout_s) as client:
        for asset, url in sidecars.items():
            t0 = time.perf_counter()
            try:
                r = await client.get(f"{url.rstrip('/')}/v1.0/healthz")
                lat_ms = (time.perf_counter() - t0) * 1000.0
                ok = r.status_code in (200, 204)
                any_ok = any_ok or ok
                sidecar_ok_by_url[url.rstrip("/")] = ok
                snap["sidecars"][asset] = {"reachable": True, "ok": ok, "latency_ms": round(lat_ms, 2)}
                ev = _stable_id("dapr-hz", asset, pseq, ts.isoformat(), ok, round(lat_ms, 1))
                if state.remember(ev):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev,
                        asset=asset, kind="metric", observed=ts,
                        action="recovery" if ok else "degradation",
                        outcome="success" if ok else "failure",
                        latency_ms=round(lat_ms, 2), error_rate=0.0 if ok else 1.0,
                    ))
            except Exception as exc:  # noqa: BLE001
                lat_ms = (time.perf_counter() - t0) * 1000.0
                sidecar_ok_by_url[url.rstrip("/")] = False
                snap["sidecars"][asset] = {"reachable": False, "ok": False, "error": type(exc).__name__}
                ev = _stable_id("dapr-down", asset, pseq, ts.isoformat(), type(exc).__name__)
                if state.remember(ev):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev,
                        asset=asset, kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(lat_ms, 2), error_rate=1.0,
                    ))
        if invoke_probe:
            caller_asset, callee_asset, invoke_url = invoke_probe
            t0 = time.perf_counter()
            try:
                ri = await client.get(invoke_url)
                i_ms = (time.perf_counter() - t0) * 1000.0
                ok = ri.status_code == 200
                snap["invoke_probe"] = {"ok": ok, "status_code": ri.status_code, "latency_ms": round(i_ms, 2)}
                ev_t = _stable_id("dapr-tr", caller_asset, callee_asset, pseq, ts.isoformat(), ok, round(i_ms, 1))
                if state.remember(ev_t):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=tr_src, event_id=ev_t,
                        asset=caller_asset, peer=callee_asset, kind="trace", observed=ts,
                        action="request", outcome="success" if ok else "failure",
                        latency_ms=round(i_ms, 2),
                    ))
            except Exception as exc:  # noqa: BLE001
                i_ms = (time.perf_counter() - t0) * 1000.0
                snap["invoke_probe"] = {"ok": False, "error": type(exc).__name__}
                ev_t = _stable_id("dapr-tr-err", caller_asset, callee_asset, pseq, ts.isoformat(), type(exc).__name__)
                tr_action = "dependency_timeout" if isinstance(exc, httpx.TimeoutException) else "request"
                if state.remember(ev_t):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=tr_src, event_id=ev_t,
                        asset=caller_asset, peer=callee_asset, kind="trace", observed=ts,
                        action=tr_action, outcome="failure", latency_ms=round(i_ms, 2),
                    ))
            state.last_success_by_source[tr_src] = ts.isoformat()
        if state_probe:
            sidecar_url, store_name, key_name, store_asset = state_probe
            if not sidecar_ok_by_url.get(sidecar_url.rstrip("/"), True):
                snap["state_probe"] = {"skipped": "sidecar_unhealthy"}
            else:
                t0 = time.perf_counter()
                try:
                    rs = await client.get(f"{sidecar_url.rstrip('/')}/v1.0/state/{store_name}/{key_name}")
                    s_ms = (time.perf_counter() - t0) * 1000.0
                    ok = rs.status_code in (200, 204)
                    snap["state_probe"] = {"ok": ok, "status_code": rs.status_code, "latency_ms": round(s_ms, 2)}
                    ev_s = _stable_id("dapr-st", store_asset, pseq, ts.isoformat(), ok, rs.status_code)
                    if state.remember(ev_s):
                        events.append(SecurityEventV2(
                            version=2, tenant=tenant, source=source, event_id=ev_s,
                            asset=store_asset, kind="metric", observed=ts,
                            action="recovery" if ok else "degradation",
                            outcome="success" if ok else "failure",
                            latency_ms=round(s_ms, 2), error_rate=0.0 if ok else 1.0,
                        ))
                except Exception as exc:  # noqa: BLE001
                    s_ms = (time.perf_counter() - t0) * 1000.0
                    snap["state_probe"] = {"ok": False, "error": type(exc).__name__}
                    ev_s = _stable_id("dapr-st-err", store_asset, pseq, ts.isoformat(), type(exc).__name__)
                    if state.remember(ev_s):
                        events.append(SecurityEventV2(
                            version=2, tenant=tenant, source=source, event_id=ev_s,
                            asset=store_asset, kind="metric", observed=ts,
                            action="degradation", outcome="failure",
                            latency_ms=round(s_ms, 2), error_rate=1.0,
                        ))
    if any_ok:
        state.consecutive_failures[source] = 0
        state.last_success_by_source[source] = ts.isoformat()
    else:
        state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
    return events, snap
