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
import math
import os
import re
import stat
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import quote

import asyncpg
import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)

from backend.opensearch_stats import summarize as summarize_opensearch_nodes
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
    # Offset may point into an oversized, deliberately unparsed record.
    # Persist this fact so its continuation cannot be misclassified on restart.
    log_discarding: set[str] = field(default_factory=set)
    log_identities: dict[str, tuple[int, int]] = field(default_factory=dict)
    log_generations: dict[str, int] = field(default_factory=dict)
    # A readable prefix is not a complete configured log roster.
    log_incomplete_sources: set[str] = field(default_factory=set)
    log_last_poll: dict[str, str] = field(default_factory=dict)
    airflow_last_poll: dict[str, str] = field(default_factory=dict)
    airflow_poll_revision: dict[str, int] = field(default_factory=dict)
    airflow_incomplete_sources: set[str] = field(default_factory=set)
    # Freshness/source maps belong to a single tenant; Airflow dedup also
    # binds provider source so overlapping provider IDs cannot suppress facts.
    airflow_owner: str | None = None

    # Auxiliary O(1) membership index kept lazily synchronized with seen_event_ids
    # so external list mutations/replacements never drift from remember()/has_seen().
    _seen_set: set[str] = field(default_factory=set, init=False, repr=False, compare=False)
    _seen_list_id: int = field(default=0, init=False, repr=False, compare=False)
    _seen_list_len: int = field(default=0, init=False, repr=False, compare=False)
    _seen_head: str | None = field(default=None, init=False, repr=False, compare=False)
    _seen_tail: str | None = field(default=None, init=False, repr=False, compare=False)

    def _sync_seen_index(self) -> None:
        lst = self.seen_event_ids
        n = len(lst)
        head = lst[0] if n else None
        tail = lst[-1] if n else None
        if (
            id(lst) != self._seen_list_id
            or n != self._seen_list_len
            or head != self._seen_head
            or tail != self._seen_tail
        ):
            self._seen_set = set(lst)
            self._seen_list_id = id(lst)
            self._seen_list_len = n
            self._seen_head = head
            self._seen_tail = tail

    def _record_seen_meta(self) -> None:
        lst = self.seen_event_ids
        n = len(lst)
        self._seen_list_id = id(lst)
        self._seen_list_len = n
        self._seen_head = lst[0] if n else None
        self._seen_tail = lst[-1] if n else None

    def has_seen(self, event_id: str) -> bool:
        """O(1) membership check synchronized with seen_event_ids."""
        self._sync_seen_index()
        return event_id in self._seen_set

    def next_poll_seq(self) -> int:
        self.poll_seq += 1
        return self.poll_seq

    def remember(self, event_id: str) -> bool:
        """Return True if event_id is new; False if already emitted before restart."""
        self._sync_seen_index()
        if event_id in self._seen_set:
            return False
        self.seen_event_ids.append(event_id)
        self._seen_set.add(event_id)
        overflow = len(self.seen_event_ids) - self.max_seen_cache
        if overflow > 0:
            evicted = self.seen_event_ids[:overflow]
            del self.seen_event_ids[:overflow]
            # Evicted IDs might appear later in the list if caller inserted duplicates externally.
            remaining = self.seen_event_ids
            for old_id in evicted:
                if old_id not in self._seen_set:
                    continue
                if overflow > 16:
                    self._seen_set = set(remaining)
                    break
                if old_id not in remaining:
                    self._seen_set.discard(old_id)
        self._record_seen_meta()
        return True

    def bind_legacy_airflow_cache(self, *, tenant: str, source: str) -> None:
        """Explicit sole-provider migration of the previously unscoped cache.

        Caller must establish that every legacy Airflow event ID belongs to
        this tenant/source. A multiplexed old cache needs external reconciliation;
        it cannot be inferred from hashes or freshness timestamps. No signed
        event identity changes. Old task-inspection markers remain untrusted.
        """
        owner, prefix = _airflow_scope(tenant, source)
        if self.airflow_owner not in (None, owner):
            raise ValueError("Airflow collector state belongs to another tenant")
        if self.airflow_owner is None and any(x.startswith("afscope:") for x in self.seen_event_ids):
            raise ValueError("scoped Airflow cache lacks its tenant binding")
        if any(_legacy_airflow_event_id(x) for x in self.seen_event_ids):
            if any(x.startswith("afscope:") for x in self.seen_event_ids):
                raise ValueError("mixed scoped/legacy cache requires explicit reconciliation")
            self.seen_event_ids = [prefix + x if _legacy_airflow_event_id(x) else x
                                   for x in self.seen_event_ids]
        self.airflow_owner = owner

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        payload = {
            "log_offsets": self.log_offsets,
            "log_discarding": sorted(self.log_discarding),
            "log_identities": self.log_identities,
            "log_generations": self.log_generations,
            "log_incomplete_sources": sorted(self.log_incomplete_sources),
            "log_last_poll": self.log_last_poll,
            "airflow_last_poll": self.airflow_last_poll,
            "airflow_poll_revision": self.airflow_poll_revision,
            "airflow_incomplete_sources": sorted(self.airflow_incomplete_sources),
            "airflow_owner": self.airflow_owner,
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
            log_discarding={str(x) for x in (raw.get("log_discarding") or [])},
            log_identities={str(k): (int(v[0]), int(v[1])) for k, v in (raw.get("log_identities") or {}).items() if isinstance(v, list) and len(v) == 2},
            log_generations={str(k): int(v) for k, v in (raw.get("log_generations") or {}).items()},
            log_incomplete_sources={str(x) for x in (raw.get("log_incomplete_sources") or [])},
            log_last_poll={str(k): str(v) for k, v in (raw.get("log_last_poll") or {}).items()},
            airflow_last_poll={str(k): str(v) for k, v in (raw.get("airflow_last_poll") or {}).items()},
            airflow_poll_revision={str(k): int(v) for k, v in (raw.get("airflow_poll_revision") or {}).items()},
            airflow_incomplete_sources={str(x) for x in (raw.get("airflow_incomplete_sources") or [])},
            airflow_owner=raw.get("airflow_owner"),
        )


def _airflow_scope(tenant: str, source: str) -> tuple[str, str]:
    if not isinstance(tenant, str) or not tenant or not isinstance(source, str) or not source:
        raise ValueError("Airflow collector tenant/source scope required")
    owner = hashlib.sha256(tenant.encode("utf-8")).hexdigest()
    scope = hashlib.sha256(json.dumps([tenant, source], separators=(",", ":")).encode("utf-8")).hexdigest()
    return owner, f"afscope:{scope}:"


def _legacy_airflow_event_id(value: str) -> bool:
    return value.startswith(("af-down-", "af-api-", "af-sched-", "af-meta-", "af-pool-", "af-run-", "af-retry-"))


def _collector_timestamp(now: datetime | None) -> datetime:
    stamp = now if now is not None else datetime.now(UTC)
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("collector observation time must be timezone-aware")
    return stamp.astimezone(UTC).replace(microsecond=0)


def _require_poll_order(stamp: datetime, *previous: str | None) -> None:
    for raw in previous:
        if raw is not None:
            prior = datetime.fromisoformat(raw)
            if prior.utcoffset() is None or stamp < prior:
                raise ValueError("collector observation regresses the recorded poll clock")


def _stable_id(prefix: str, *parts: Any) -> str:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:20]
    return f"{prefix}-{h}"


def _bounded_ratio(val: float) -> float:
    return round(min(1.0, max(0.0, float(val))), 6)


class ProcMetrics(TypedDict):
    cpu_ratio: float | None
    memory_ratio: float | None
    rss_bytes: float | None
    procs: float | None
    load1_per_logical_cpu: float | None
    load_ratio_censored: bool | None
    logical_cpu_count: int | None
    load_measurement: str


def _read_proc_metrics(pids: list[int] | None = None) -> ProcMetrics:
    """Read Linux load pressure and process RSS; keep the signed legacy ratio unchanged.

    The local snapshot exposes uncensored load pressure, not CPU utilization.
    A missing raw value has unknown censoring, even if an older signed record is capped.
    """
    snapshot: ProcMetrics = {
        "cpu_ratio": None, "memory_ratio": None, "rss_bytes": None, "procs": None,
        "load1_per_logical_cpu": None, "load_ratio_censored": None,
        "logical_cpu_count": None, "load_measurement": "host_1m_load_per_logical_cpu",
    }
    if os.name != "posix":
        return snapshot
    # POSIX builds can omit either API. Keep independent readings available.
    try:
        load1 = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
        cpus = os.cpu_count()
        if load1 is not None and cpus and cpus > 0 and math.isfinite(load1) and load1 >= 0:
            raw_load_ratio = load1 / cpus
            if math.isfinite(raw_load_ratio):
                snapshot["cpu_ratio"] = _bounded_ratio(raw_load_ratio)
                snapshot["load1_per_logical_cpu"] = raw_load_ratio
                snapshot["load_ratio_censored"] = raw_load_ratio > 1.0
                snapshot["logical_cpu_count"] = cpus
    except (OSError, ValueError):
        pass
    if not hasattr(os, "sysconf"):
        return snapshot
    target_pids = [os.getpid()] if pids is None else list(dict.fromkeys(pids))
    rss_bytes = 0
    proc_count = 0
    for pid in target_pids:
        if type(pid) is not int or pid <= 0:
            continue
        try:
            pages = int(Path(f"/proc/{pid}/statm").read_text(encoding="utf-8").split()[1])
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages < 0 or page_size <= 0:
                continue
            rss_bytes += pages * page_size
            proc_count += 1
        except (OSError, ValueError, IndexError, OverflowError):
            continue
    mem_ratio = None
    # RSS across only some of the requested processes is not complete RSS.
    if proc_count and proc_count == len(target_pids):
        try:
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1]) * 1024
                    if mem_total > 0:
                        mem_ratio = _bounded_ratio(rss_bytes / mem_total)
                    break
        except (OSError, ValueError, IndexError, OverflowError):
            pass
    rss = float(rss_bytes) if proc_count else None
    snapshot["memory_ratio"] = mem_ratio
    snapshot["rss_bytes"] = rss
    snapshot["procs"] = float(proc_count)
    return snapshot


def _read_local_tcp_connections(ports: set[int]) -> dict[str, int | None]:
    """Count observed IPv4 loopback TCP socket states, not unobserved zeros."""
    unavailable = {"established": None, "listen": None}
    if os.name != "posix":
        return unavailable
    est = 0
    listen = 0
    try:
        rows = Path("/proc/net/tcp").read_text(encoding="utf-8").splitlines()
        if not rows or rows[0].split()[:4] != ["sl", "local_address", "rem_address", "st"]:
            return unavailable
        for line in rows[1:]:
            cols = line.split()
            if (len(cols) < 4 or not re.fullmatch(r"[0-9A-Fa-f]{8}:[0-9A-Fa-f]{4}", cols[1])
                    or not re.fullmatch(r"[0-9A-Fa-f]{8}:[0-9A-Fa-f]{4}", cols[2])):
                return unavailable
            local_addr, local_hex = cols[1].split(":")
            remote_addr, remote_hex = cols[2].split(":")
            local_port, remote_port = int(local_hex, 16), int(remote_hex, 16)
            state = cols[3]
            # Linux /proc/net/tcp emits IPv4 in host byte order. Wildcard
            # listeners accept loopback; foreign connections are not loopback.
            shift = 0 if sys.byteorder == "little" else 24
            local_loopback = ((int(local_addr, 16) >> shift) & 0xff) == 127
            remote_loopback = ((int(remote_addr, 16) >> shift) & 0xff) == 127
            if state == "01" and local_loopback and remote_loopback and (local_port in ports or remote_port in ports):
                est += 1
            elif state == "0A" and (local_loopback or local_addr == "00000000") and local_port in ports:
                listen += 1
    except (OSError, ValueError):
        return unavailable
    return {"established": est, "listen": listen}


def _airflow_pool_snapshot(body: Any) -> dict[str, Any]:
    """Separate complete pool counts from observed nonnegative lower bounds.

    Airflow's pinned pool list is paginated. A short page, malformed/duplicate
    pool name, or absent total does not establish aggregate recovery. Open
    slots are independent: signed overcommit is valid, unlimited pools have
    no finite aggregate capacity.
    """
    result: dict[str, Any] = {
        "queued_tasks": None, "running_tasks": None, "open_slots": None,
        "queued_slots_observed_lower_bound": None,
        "running_slots_observed_lower_bound": None,
        "pool_roster_complete": False, "pool_capacity_unbounded": None,
        "pool_overcommit_observed": False,
        "pool_queue_saturation_observed": False,
        "pool_count_unit": "slots",
    }
    if not isinstance(body, dict) or not isinstance(body.get("pools"), list):
        return result
    pools = body["pools"]
    total = body.get("total_entries")
    bound = 2**53 - 1
    names: dict[str, list[dict[str, Any]]] = {}
    for pool in pools:
        if isinstance(pool, dict) and isinstance(pool.get("name"), str) and pool["name"].strip():
            names.setdefault(pool["name"], []).append(pool)
    unique = [rows[0] for rows in names.values() if len(rows) == 1]
    complete = type(total) is int and 0 <= total <= bound and total == len(pools) == len(unique)
    result["pool_roster_complete"] = complete
    for source_key, exact_key, lower_key in (
        ("queued_slots", "queued_tasks", "queued_slots_observed_lower_bound"),
        ("running_slots", "running_tasks", "running_slots_observed_lower_bound"),
    ):
        measured = [row[source_key] for row in unique
                    if type(row.get(source_key)) is int and 0 <= row[source_key] <= bound]
        lower = sum(measured)
        if (measured or complete and not unique) and lower <= bound:
            result[lower_key] = lower
        if complete and len(measured) == len(unique) and lower <= bound:
            result[exact_key] = lower
        if source_key == "queued_slots":
            result["pool_queue_saturation_observed"] = lower >= 4
    unlimited = any(type(row.get("slots")) is int and row["slots"] == -1 for row in unique)
    capacity_known = complete and all(type(row.get("slots")) is int and -1 <= row["slots"] <= bound for row in unique)
    result["pool_capacity_unbounded"] = True if unlimited else False if capacity_known else None
    opens = [row["open_slots"] for row in unique
             if type(row.get("open_slots")) is int and -bound <= row["open_slots"] <= bound
             and not (type(row.get("slots")) is int and row["slots"] == -1)]
    result["pool_overcommit_observed"] = any(value < 0 for value in opens)
    if complete and not result["pool_capacity_unbounded"] and len(opens) == len(unique):
        open_total = sum(opens)
        if -bound <= open_total <= bound:
            result["open_slots"] = open_total
    return result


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
    """Stage a complete returned poll before mutating its collector checkpoint.

    Cancellation during a network await cannot remember undelivered event IDs.
    Caller still owns atomic, durable ingestion after this function returns.
    Collector state is single-owner; reject a newer completed overlapping poll.
    """
    owner, prefix = _airflow_scope(tenant, source)
    if state.airflow_owner not in (None, owner):
        raise ValueError("Airflow collector state belongs to another tenant")
    if state.airflow_owner is None and any(x.startswith("afscope:") for x in state.seen_event_ids):
        raise ValueError("scoped Airflow cache lacks its tenant binding")
    if any(_legacy_airflow_event_id(x) for x in state.seen_event_ids):
        raise ValueError("unscoped legacy Airflow cache requires explicit provider binding")
    stamp = _collector_timestamp(now)
    before_poll = state.airflow_last_poll.get(source)
    before_revision = state.airflow_poll_revision.get(source, 0)
    _require_poll_order(stamp, before_poll, state.last_success_by_source.get(source))
    scoped_ids = [x[len(prefix):] for x in state.seen_event_ids if x.startswith(prefix)]
    prior_seen = set(scoped_ids)
    # At most 15 runs × four pages × 100 tasks, plus health/run/pool
    # records and markers. Do not evict old IDs in the middle of this staging.
    staged = CollectorState(
        seen_event_ids=scoped_ids,
        max_seen_cache=max(state.max_seen_cache, len(scoped_ids) + 6200),
        last_success_by_source=dict(state.last_success_by_source),
        consecutive_failures=dict(state.consecutive_failures),
    )
    events, snapshot = await _collect_airflow_api_observations(
        base_url, tenant=tenant, source=source, state=staged, auth=auth,
        timeout_s=timeout_s, max_retries=max_retries, now=stamp,
    )
    _require_poll_order(stamp, state.airflow_last_poll.get(source), state.last_success_by_source.get(source))
    if (state.airflow_owner not in (None, owner)
            or any(_legacy_airflow_event_id(x) for x in state.seen_event_ids)
            or state.airflow_last_poll.get(source) != before_poll
            or state.airflow_poll_revision.get(source, 0) != before_revision):
        raise ValueError("overlapping Airflow poll completed first")
    # No awaits in this merge; other source histories are not overwritten.
    delivered = {event_id for event_id in staged.seen_event_ids
                 if event_id not in prior_seen and state.remember(prefix + event_id)}
    state.airflow_owner = owner
    if source in staged.last_success_by_source:
        state.last_success_by_source[source] = staged.last_success_by_source[source]
    if source in staged.consecutive_failures:
        state.consecutive_failures[source] = staged.consecutive_failures[source]
    state.airflow_last_poll[source] = stamp.isoformat()
    state.airflow_poll_revision[source] = before_revision + 1
    if snapshot["task_probe_status"] in ("NOT_OBSERVED", "INCOMPLETE"):
        state.airflow_incomplete_sources.add(source)
    else:
        state.airflow_incomplete_sources.discard(source)
    return [event for event in events if event.event_id in delivered], snapshot


_AIRFLOW_TASK_PAGE = 100
_AIRFLOW_TASK_PAGES = 4
_AIRFLOW_TASK_BYTES = 2 * 1024 * 1024
_AIRFLOW_TASK_TERMINAL = frozenset({"success", "failed", "upstream_failed", "skipped", "removed"})


async def _airflow_task_roster(client: httpx.AsyncClient, dag_id: str, run_id: str) -> tuple[list[dict], int, bool]:
    """Bounded observed task facts; only one complete terminal page is conclusive.

    Airflow 2.10.5's GET query has offset/limit but no stable sort/snapshot.
    Multiple pages supply observed lower bounds; a stable total alone cannot
    justify a persistent inspected marker. Retry incomplete rosters later.
    """
    from backend.prometheus_alerts import strict_json_loads

    url = f"/api/v1/dags/{quote(dag_id, safe='')}/dagRuns/{quote(run_id, safe='')}/taskInstances"
    rows: dict[tuple[str, int | None], dict] = {}
    pages = 0
    expected = None
    offset = 0
    complete = True
    try:
        async with asyncio.timeout(3):
            for _ in range(_AIRFLOW_TASK_PAGES):
                async with client.stream("GET", url, params={"limit": _AIRFLOW_TASK_PAGE, "offset": offset},
                                         headers={"Accept-Encoding": "identity"}) as response:
                    if response.status_code != 200 or response.headers.get("content-encoding", "identity").lower() != "identity":
                        return list(rows.values()), pages, False
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                        if len(body) + len(chunk) > _AIRFLOW_TASK_BYTES:
                            return list(rows.values()), pages, False
                        body.extend(chunk)
                parsed = strict_json_loads(body)
                tasks = parsed.get("task_instances") if isinstance(parsed, dict) else None
                total = parsed.get("total_entries") if isinstance(parsed, dict) else None
                if not isinstance(tasks, list) or len(tasks) > _AIRFLOW_TASK_PAGE:
                    return list(rows.values()), pages, False
                pages += 1
                valid_total = type(total) is int and 0 <= total <= 2**53 - 1 and offset + len(tasks) <= total
                if not valid_total:
                    complete = False
                elif expected is None:
                    expected = total
                elif total != expected:
                    complete = False
                for ti in tasks:
                    if (not isinstance(ti, dict) or not isinstance(ti.get("task_id"), str)
                            or not 1 <= len(ti["task_id"]) <= 250
                            or type(ti.get("try_number")) is not int or not 0 <= ti["try_number"] <= 2**53 - 1
                            or ti.get("dag_id", dag_id) != dag_id or ti.get("dag_run_id", run_id) != run_id):
                        complete = False
                        continue
                    mapped = ti.get("map_index")
                    if mapped is not None and (type(mapped) is not int or not -1 <= mapped <= 2**53 - 1):
                        complete = False
                        continue
                    ti_state = ti.get("state")
                    if not isinstance(ti_state, str):
                        ti_state = None
                    # Older/partial envelopes can expose a positive retry fact,
                    # but missing identity or terminal status cannot close inspection.
                    if mapped is None or ti.get("dag_id") != dag_id or ti.get("dag_run_id") != run_id or ti_state not in _AIRFLOW_TASK_TERMINAL:
                        complete = False
                    key = (ti["task_id"], mapped)
                    if key in rows:
                        complete = False
                        continue
                    rows[key] = {"task_id": ti["task_id"], "map_index": mapped,
                                 "try_number": ti["try_number"], "state": ti_state}
                offset += len(tasks)
                if not valid_total or not tasks or offset >= total or total != expected:
                    return list(rows.values()), pages, bool(
                        complete and pages == 1 and expected == len(rows) == offset)
    except (TimeoutError, httpx.HTTPError, ValueError, TypeError, UnicodeError, RecursionError):
        return list(rows.values()), pages, False
    return list(rows.values()), pages, False


async def _collect_airflow_api_observations(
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
        **_airflow_pool_snapshot(None),
        "failed_runs": 0,
        "success_runs": 0,
        "task_durations_s": [],
        "task_probe_status": "NOT_OBSERVED",
        "task_pages_read": 0,
        "task_rows_observed": 0,
        "task_rosters_retryable": 0,
        "task_rosters_inspected": 0,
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
                    parsed = r.json()
                    if (not isinstance(parsed, dict) or any(
                            not isinstance(parsed.get(name), dict)
                            or not isinstance(parsed[name].get("status"), str)
                            for name in ("metadatabase", "scheduler"))
                            or (parsed.get("dag_processor") is not None and
                                not isinstance(parsed["dag_processor"], dict))):
                        last_err = "invalid_health_payload"
                    else:
                        health_data = parsed
                        snapshot["reachable"] = True
                        snapshot["api_latency_ms"] = round(health_ms, 2)
                        break
                else:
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

        meta_st = str((health_data.get("metadatabase") or {}).get("status", "unknown")).lower()
        sched_st = str((health_data.get("scheduler") or {}).get("status", "unknown")).lower()
        dagp_st = str((health_data.get("dag_processor") or {}).get("status", "unknown")).lower()
        snapshot["metadatabase_status"] = meta_st
        snapshot["scheduler_status"] = sched_st
        snapshot["dag_processor_status"] = dagp_st
        meta_known = meta_st in ("healthy", "unhealthy")
        sched_known = sched_st in ("healthy", "unhealthy")
        if meta_known and sched_known:
            state.consecutive_failures[source] = 0
            state.last_success_by_source[source] = ts.isoformat()
        else:
            # A reachable endpoint is not evidence that required components
            # are healthy, unhealthy, or completely observed.
            snapshot["collector_status"] = "INCOMPLETE_HEALTH"
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1

        # API health & latency observation
        api_ev_id = _stable_id("af-api", ts.isoformat(), round(health_ms, 1), meta_st, sched_st)
        if meta_known and state.remember(api_ev_id):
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
        if sched_known and state.remember(sched_ev_id):
            events.append(SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=sched_ev_id,
                asset="airflow-scheduler", kind="metric", observed=ts,
                action="degradation" if sched_st != "healthy" else "recovery",
                outcome="failure" if sched_st != "healthy" else "success",
                error_rate=1.0 if sched_st != "healthy" else 0.0,
            ))

        # Metadata DB health observation from Airflow perspective
        if meta_st == "unhealthy":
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
                snapshot.update(_airflow_pool_snapshot(r_pools.json()))
                queued = snapshot["queued_tasks"]
                overcommit = snapshot["pool_overcommit_observed"]
                saturation = snapshot["pool_queue_saturation_observed"] or overcommit
                if queued is not None or saturation:
                    if overcommit and not snapshot["pool_queue_saturation_observed"]:
                        pool_ev_id = _stable_id("af-pool-overcommit", ts.isoformat(), queued, snapshot["running_tasks"])
                    else:
                        pool_ev_id = (_stable_id("af-pool", ts.isoformat(), queued, snapshot["running_tasks"])
                                      if queued is not None else _stable_id("af-pool-partial", ts.isoformat(),
                                                                           snapshot["queued_slots_observed_lower_bound"]))
                    if state.remember(pool_ev_id):
                        events.append(SecurityEventV2(
                            version=2, tenant=tenant, source=source, event_id=pool_ev_id,
                            asset="airflow-worker", kind="metric", observed=ts,
                            action="saturation" if saturation else "recovery",
                            outcome="success",
                            queue_depth=queued,
                        ))
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")

        # Recent DAG runs -> real workflow outcomes & task execution durations
        try:
            r_runs = await client.get("/api/v1/dags/~/dagRuns", params={"limit": 30, "order_by": "-execution_date"})
            if r_runs.status_code == 200:
                runs = r_runs.json().get("dag_runs")
                if not isinstance(runs, list):
                    raise TypeError("invalid DAG run roster")
                failed = sum(1 for dr in runs if isinstance(dr, dict) and dr.get("state") == "failed")
                succ = sum(1 for dr in runs if isinstance(dr, dict) and dr.get("state") == "success")
                snapshot["failed_runs"] = failed
                snapshot["success_runs"] = succ
                durations: list[float] = []
                for dr in runs[:15]:
                    if not isinstance(dr, dict):
                        snapshot["task_rosters_retryable"] += 1
                        continue
                    run_duration_ms = None
                    st_str, en_str = dr.get("start_date"), dr.get("end_date")
                    if st_str and en_str:
                        try:
                            d_s = (datetime.fromisoformat(en_str)
                                   - datetime.fromisoformat(st_str)).total_seconds()
                            if d_s >= 0:
                                durations.append(round(d_s, 3))
                                # Never borrow another run's duration, or cap
                                # an oversized measured duration to a false value.
                                if d_s <= 3600:
                                    run_duration_ms = round(d_s * 1000.0, 2)
                        except (ValueError, TypeError, OverflowError):
                            pass
                    dr_state = str(dr.get("state") or "unknown").lower()
                    run_id, dag_id = dr.get("dag_run_id"), dr.get("dag_id")
                    if dr_state not in ("failed", "success"):
                        if dr_state not in ("queued", "running"):
                            snapshot["task_rosters_retryable"] += 1
                        continue
                    if not isinstance(run_id, str) or not run_id or not isinstance(dag_id, str) or not dag_id:
                        snapshot["task_rosters_retryable"] += 1
                        continue
                    ev_id = _stable_id("af-run", dag_id, run_id, dr_state)
                    if state.remember(ev_id):
                        events.append(SecurityEventV2(
                            version=2, tenant=tenant, source=source, event_id=ev_id,
                            asset="airflow-worker", kind="metric", observed=ts,
                            action="degradation" if dr_state == "failed" else "recovery",
                            outcome="failure" if dr_state == "failed" else "success",
                            latency_ms=run_duration_ms,
                            error_rate=1.0 if dr_state == "failed" else 0.0,
                        ))
                    # A delivered DAG outcome does not prove that its separate
                    # task query succeeded. Retry incomplete queries on later
                    # polls, while deduplicating already delivered retry facts.
                    # Ignore legacy inspection markers: they may represent
                    # only page zero. Revalidate against the v2 completeness rule.
                    if (len(dag_id) > 250 or len(run_id) > 250
                            or dag_id in (".", "..", "~") or run_id in (".", "..", "~")):
                        snapshot["task_rosters_retryable"] += 1
                        continue
                    inspected_id = _stable_id("af-tasks-inspected-v2", dag_id, run_id, dr_state)
                    if state.has_seen(inspected_id):
                        continue
                    tasks, pages, complete = await _airflow_task_roster(client, dag_id, run_id)
                    snapshot["task_pages_read"] = snapshot.get("task_pages_read", 0) + pages
                    snapshot["task_rows_observed"] = snapshot.get("task_rows_observed", 0) + len(tasks)
                    if not complete:
                        snapshot["task_rosters_retryable"] = snapshot.get("task_rosters_retryable", 0) + 1
                    for ti in tasks:
                        tries = ti["try_number"]
                        ti_state = ti["state"]
                        if tries <= 1 or ti_state not in ("success", "failed", "upstream_failed", "up_for_retry"):
                            continue
                        mapped = ti["map_index"]
                        # Map instances are distinct. Preserve old unmapped
                        # terminal event IDs; an active retry fact no longer
                        # consumes its later terminal observation identity.
                        if mapped is not None and mapped >= 0:
                            retry_id = _stable_id("af-retry-map", dag_id, run_id, ti["task_id"], mapped, tries, ti_state)
                        elif ti_state == "up_for_retry":
                            retry_id = _stable_id("af-retry-active", dag_id, run_id, ti["task_id"], tries)
                        else:
                            retry_id = _stable_id("af-retry", dag_id, run_id, ti["task_id"], tries)
                        if state.remember(retry_id):
                            snapshot["retried_tasks"] = int(snapshot.get("retried_tasks", 0)) + 1
                            events.append(SecurityEventV2(
                                version=2, tenant=tenant, source=source, event_id=retry_id,
                                asset="airflow-worker", kind="metric", observed=ts,
                                action="recovery" if ti_state == "success" else "degradation",
                                outcome="success" if ti_state == "success" else "failure",
                                queue_depth=tries,
                            ))
                    if complete:
                        state.remember(inspected_id)
                        snapshot["task_rosters_inspected"] = snapshot.get("task_rosters_inspected", 0) + 1
                snapshot["task_durations_s"] = durations
                # Scope is only the selected recent completed runs, not every
                # historical task or a transactional snapshot of the server.
                snapshot["task_probe_status"] = ("INCOMPLETE" if snapshot["task_rosters_retryable"]
                                                 else "SELECTED_RUNS_OBSERVED")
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
                unknown_cnt = 0
                for tgt in active:
                    try:
                        labels = tgt.get("labels") or {}
                        job = str(labels.get("job") or "unknown-target").replace("_", "-")
                        health = str(tgt.get("health") or "unknown").lower()
                        if job == "prometheus":
                            continue
                        if health not in ("up", "down"):
                            unknown_cnt += 1
                            continue  # absent health is not confirmed failed scrape
                        is_up = health == "up"
                        t_ev_id = _stable_id("prom-tgt", ts.isoformat(), job, health, str(tgt.get("lastError", ""))[:40])
                        event = SecurityEventV2(
                            version=2, tenant=tenant, source=source, event_id=t_ev_id,
                            asset=job, kind="metric", observed=ts,
                            action="recovery" if is_up else "degradation",
                            outcome="success" if is_up else "failure",
                            error_rate=0.0 if is_up else 1.0,
                        )
                        if is_up:
                            up_cnt += 1
                        else:
                            down_jobs.append(job)
                        if state.remember(t_ev_id):
                            events.append(event)
                    except (AttributeError, TypeError, ValueError):
                        unknown_cnt += 1
                snapshot["targets_unknown"] = unknown_cnt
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
                    n_series = float(res_list[0]["value"][1])
                    if math.isfinite(n_series) and n_series >= 0:
                        snapshot["tsdb_head_series"] = n_series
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
        """, timeout=3)
        lat_ms = (time.perf_counter() - t0) * 1000.0
        try:
            values = {name: row[name] for name in ("total_conns", "active_conns", "lock_waits", "rollbacks", "db_bytes")}
            if any(type(v) is not int or v < 0 for v in values.values()):
                raise ValueError("invalid PostgreSQL telemetry counters")
            ev_id = _stable_id("pg-stat", asset, pseq, ts.isoformat(), values["total_conns"], values["lock_waits"])
            degraded = values["lock_waits"] > 0 or lat_ms > 500.0
            event = SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=ev_id,
                asset=asset, kind="metric", observed=ts,
                action="degradation" if degraded else "recovery",
                outcome="failure" if degraded else "success",
                connections=values["total_conns"],
                latency_ms=round(lat_ms, 2),
                queue_depth=values["lock_waits"],
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            # The query returned, but its evidence is invalid. Do not convert
            # this collector-quality failure into an incident on the server.
            state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            snap.update({"query_executed": True, "collector_status": "INVALID_TELEMETRY", "error": type(exc).__name__})
            return [], snap
        snap.update({"reachable": True, "query_latency_ms": round(lat_ms, 2), **values})
        state.consecutive_failures[source] = 0
        state.last_success_by_source[source] = ts.isoformat()
        return [event] if state.remember(ev_id) else [], snap
    except Exception as exc:  # noqa: BLE001
        lat_ms = (time.perf_counter() - t0) * 1000.0
        state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
        snap["error"] = type(exc).__name__
        ev_id = _stable_id("pg-query-down", asset, pseq, ts.isoformat(), type(exc).__name__)
        return ([SecurityEventV2(
            version=2, tenant=tenant, source=source, event_id=ev_id,
            asset=asset, kind="metric", observed=ts, action="degradation", outcome="failure",
            latency_ms=round(lat_ms, 2), error_rate=1.0,
        )] if state.remember(ev_id) else []), snap
    finally:
        try:
            await conn.close(timeout=2)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")


_LOG_POLL_MAX_EVENTS = 8192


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
    ts = _collector_timestamp(now)
    _require_poll_order(ts, state.log_last_poll.get(source), state.last_success_by_source.get(source))
    if len(log_files) > 256:
        raise ValueError("configured log roster exceeds per-poll budget")
    events: list[SecurityEventV2] = []
    if type(max_lines_per_file) is not int or not 1 <= max_lines_per_file <= 10000:
        raise ValueError("invalid per-file emission budget")
    counts = {"errors": 0, "retries": 0, "config_changes": 0, "lines_scanned": 0, "oversized_lines_dropped": 0}
    counts.update(files_expected=len(log_files), files_readable=0, files_complete=0, files_rotated=0)
    # Fair per-file share avoids starving later paths while bounding retained
    # event objects even when a large configured roster is simultaneously hot.
    emit_budget = min(max_lines_per_file, _LOG_POLL_MAX_EVENTS // max(1, len(log_files)))
    counts["emission_budget_per_file"] = emit_budget
    limit = 1024 * 1024
    for asset, path in log_files.items():
        try:
            if not path.is_file():
                continue
            key = str(path.resolve())
            offset = state.log_offsets.get(key, 0)
            generation = state.log_generations.get(key, 0)
            # O_NONBLOCK avoids blocking on a non-regular file substituted
            # between the path check and open. Inspect the opened descriptor,
            # never a separate path stat which may identify a different file.
            with open(path, "rb", opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NONBLOCK", 0))) as fh:
                info = os.fstat(fh.fileno())
                if not stat.S_ISREG(info.st_mode):
                    continue
                identity = (info.st_dev, info.st_ino) if info.st_ino else None
                previous = state.log_identities.get(key)
                reset = offset > info.st_size or (identity is not None and previous is not None and identity != previous)
                if reset:
                    offset = 0
                    generation += 1
                fh.seek(offset)
                chunk = fh.read(limit)
                observed_end = max(info.st_size, offset + len(chunk))
            # A pre-upgrade state with no identity retains its offset. Do not
            # replay pre-upgrade logs merely because identity is newly stored.
            if identity is not None:
                state.log_identities[key] = identity
            state.log_generations[key] = generation
            if reset:
                state.log_discarding.discard(key)
                counts["files_rotated"] += 1
        except (OSError, ValueError):
            # An inaccessible/rotated file during this poll is not freshness.
            continue
        counts["files_readable"] += 1
        state.log_offsets[key] = offset
        discarding = key in state.log_discarding
        if not chunk:
            if offset >= observed_end and not discarding and not reset:
                counts["files_complete"] += 1
            continue
        cursor = 0
        if discarding:
            end = chunk.find(b"\n")
            if end < 0:
                state.log_offsets[key] = offset + len(chunk)
                continue
            cursor = end + 1
            state.log_discarding.discard(key)
        emitted_for_file = 0
        while cursor < len(chunk) and emitted_for_file < emit_budget:
            end = chunk.find(b"\n", cursor)
            if end < 0:
                # Incomplete trailing record remains for next poll. A record
                # larger than the whole read budget is explicitly discarded
                # until newline; never treat its fragments as separate facts.
                if cursor == 0 and len(chunk) == limit:
                    state.log_discarding.add(key)
                    counts["oversized_lines_dropped"] += 1
                    cursor = len(chunk)
                break
            line_offset = offset + cursor
            line = chunk[cursor:end].decode("utf-8", errors="replace")
            cursor = end + 1
            counts["lines_scanned"] += 1
            if _LOG_RETRY_RE.search(line):
                counts["retries"] += 1
                ev_id = _stable_id("log-retry", key, generation, line_offset, line[:80])
                action, outcome, change = "audit", "unknown", None
            elif _LOG_ERROR_RE.search(line):
                counts["errors"] += 1
                ev_id = _stable_id("log-err", key, generation, line_offset, line[:80])
                action, outcome, change = "error", "failure", None
            elif _LOG_CONFIG_RE.search(line):
                counts["config_changes"] += 1
                ev_id = _stable_id("log-cfg", key, generation, line_offset, line[:80])
                action, outcome, change = "config_change", "success", _stable_id("chg", key, generation, line_offset)
            else:
                continue
            event = SecurityEventV2(
                version=2, tenant=tenant, source=source, event_id=ev_id,
                asset=asset, kind="log", observed=ts,
                action=action, outcome=outcome, change_id=change,
            )
            if state.remember(ev_id):
                events.append(event)
                emitted_for_file += 1
        # Advance only through actual processed records; a poll budget is not
        # permission to lose subsequent records that happened to share a read.
        state.log_offsets[key] = offset + cursor
        if offset + cursor >= observed_end and key not in state.log_discarding and not discarding and not reset:
            counts["files_complete"] += 1
    counts["files_unavailable"] = counts["files_expected"] - counts["files_readable"]
    counts["files_pending"] = counts["files_readable"] - counts["files_complete"]
    state.log_last_poll[source] = ts.isoformat()
    if counts["files_expected"] and counts["files_complete"] == counts["files_expected"]:
        state.last_success_by_source[source] = ts.isoformat()
        state.consecutive_failures[source] = 0
        state.log_incomplete_sources.discard(source)
    else:
        state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
        state.log_incomplete_sources.add(source)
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
    """Collect host load pressure, process RSS and local loopback TCP metadata."""
    ts = (now or datetime.now(UTC)).replace(microsecond=0)
    pseq = state.next_poll_seq()
    proc = _read_proc_metrics(pids)
    tcp = _read_local_tcp_connections({8080, 5432} if ports is None else ports)
    m_events: list[SecurityEventV2] = []
    n_events: list[SecurityEventV2] = []
    cpu, memory = proc["cpu_ratio"], proc["memory_ratio"]
    # Missing CPU breaks consecutive observed high-load evidence, rather than
    # becoming an artificial low-load recovery sample.
    if cpu is not None and cpu >= 0.95:
        state.consecutive_high_load += 1
    else:
        state.consecutive_high_load = 0
    is_saturated = state.consecutive_high_load >= 2 or (memory is not None and memory >= 0.92)
    metrics_complete = cpu is not None and memory is not None
    if metrics_complete or is_saturated:
        m_id = _stable_id("host-m", pseq, ts.isoformat(), cpu, memory, is_saturated)
        if state.remember(m_id):
            m_events.append(SecurityEventV2(
                version=2, tenant=tenant, source=metric_source, event_id=m_id,
                asset=metric_asset, kind="metric", observed=ts,
                action="saturation" if is_saturated else "recovery",
                outcome="success", cpu_ratio=cpu, memory_ratio=memory,
            ))
    if metrics_complete:
        state.last_success_by_source[metric_source] = ts.isoformat()
        state.consecutive_failures[metric_source] = 0
    else:
        state.consecutive_failures[metric_source] = state.consecutive_failures.get(metric_source, 0) + 1

    est, listen = tcp["established"], tcp["listen"]
    if est is not None and listen is not None:
        n_id = _stable_id("host-net", pseq, ts.isoformat(), est, listen)
        if state.remember(n_id):
            peer_id = peer_asset or pseudonymize("127.0.0.1:postgres", salt, prefix="peer")
            n_events.append(SecurityEventV2(
                version=2, tenant=tenant, source=net_source, event_id=n_id,
                asset=net_asset, kind="network", observed=ts,
                action="flow", outcome="success" if listen > 0 else "unknown",
                peer=peer_id, connections=est + listen, bytes_sent=None, protocol="tcp",
            ))
        state.last_success_by_source[net_source] = ts.isoformat()
        state.consecutive_failures[net_source] = 0
    else:
        state.consecutive_failures[net_source] = state.consecutive_failures.get(net_source, 0) + 1

    return m_events, n_events, {"proc": proc, "tcp": tcp}


class LocalOTLPMetricsReceiver:
    """Minimal read-only HTTP/JSON OTLP /v1/metrics receiver for real Airflow OpenTelemetry export."""

    _MAX_CONNECTIONS = 64

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self._lifecycle = asyncio.Lock()
        self._stopping = False
        self._handlers: set[asyncio.Task[None]] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self.received_batches: int = 0
        self.metric_names: set[str] = set()
        self.last_received_at: datetime | None = None

    async def start(self) -> int:
        async with self._lifecycle:
            if self._server is not None:
                return self.port
            self._stopping = False
            self._server = await asyncio.start_server(self._accept, self.host, self.port)
            sock = self._server.sockets[0]
            self.port = int(sock.getsockname()[1])
            return self.port

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Register synchronously, including tasks which have not run yet. This
        # bounds concurrent partial requests and makes shutdown own every
        # accepted socket, not just the listening socket.
        if self._stopping or len(self._handlers) >= self._MAX_CONNECTIONS:
            writer.close()
            return
        self._writers.add(writer)
        task = asyncio.create_task(self._handle(reader, writer))
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    async def stop(self) -> None:
        async with self._lifecycle:
            self._stopping = True
            server = self._server
            self._server = None
            if server is not None:
                server.close()
            handlers = tuple(self._handlers)
            writers = tuple(self._writers)
            # Close transports even if the corresponding task was cancelled
            # before its coroutine's finally block ever began.
            for writer in writers:
                writer.close()
            for task in handlers:
                task.cancel()
            try:
                if handlers:
                    await asyncio.gather(*handlers, return_exceptions=True)
                if server is not None:
                    await server.wait_closed()
            finally:
                self._handlers.difference_update(handlers)
                self._writers.difference_update(writers)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # This deliberately small receiver observes arrival, not authenticated
        # telemetry or authorization. Never advance freshness for a malformed
        # envelope, unknown endpoint, or truncated body.
        async def respond(status: str, *, binary: bool = False) -> None:
            payload = b"" if binary else b"{}"
            media = "application/x-protobuf" if binary else "application/json"
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: {media}\r\n"
                f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii") + payload
            )
            await asyncio.wait_for(writer.drain(), timeout=2.0)

        try:
            header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            headers = header_bytes.decode("latin1").splitlines()
            request = headers[0].split() if headers else []
            if (len(request) != 3 or request[0] != "POST" or
                    request[1] != "/v1/metrics" or request[2] not in {"HTTP/1.0", "HTTP/1.1"}):
                await respond("400 Bad Request")
                return
            fields: dict[str, str] = {}
            for line in headers[1:]:
                if not line:
                    continue
                key, sep, value = line.partition(":")
                key = key.lower()
                if not sep or not key or key in fields:
                    await respond("400 Bad Request")
                    return
                fields[key] = value.strip()
            length = fields.get("content-length", "")
            if (not length.isascii() or not length.isdecimal() or len(length) > 10 or
                    "transfer-encoding" in fields):
                await respond("400 Bad Request")
                return
            content_length = int(length)
            if content_length > 2 * 1024 * 1024:
                await respond("413 Payload Too Large")
                return
            content_type = fields.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type not in {"", "application/json", "application/x-protobuf", "application/protobuf"}:
                await respond("415 Unsupported Media Type")
                return
            binary = content_type in {"application/x-protobuf", "application/protobuf"}
            if not content_length and not binary:
                await respond("400 Bad Request")
                return
            body = await asyncio.wait_for(reader.readexactly(content_length), timeout=2.0)
            names: set[str] = set()

            def remember_name(name: Any) -> None:
                if not isinstance(name, str) or not name or len(name) > 1024:
                    raise ValueError("invalid metric name")
                if len(names) < 8192:
                    names.add(name)

            try:
                if content_type == "application/json" or (not content_type and body.lstrip().startswith((b"{", b"["))):
                    parsed = json.loads(body.decode("utf-8"))
                    if not isinstance(parsed, dict) or not isinstance(parsed.get("resourceMetrics", []), list):
                        raise TypeError("invalid metrics envelope")
                    for rm in parsed.get("resourceMetrics", []):
                        if not isinstance(rm, dict) or not isinstance(rm.get("scopeMetrics", []), list):
                            raise TypeError("invalid resource metrics")
                        for sm in rm.get("scopeMetrics", []):
                            if not isinstance(sm, dict) or not isinstance(sm.get("metrics", []), list):
                                raise TypeError("invalid scope metrics")
                            for metric in sm.get("metrics", []):
                                remember_name(metric.get("name") if isinstance(metric, dict) else None)
                    binary = False
                else:
                    # Decode the pinned OTLP schema. A valid serialization of
                    # unknown fields (or a valid empty export) is not evidence
                    # that the sender delivered a metric.
                    request = ExportMetricsServiceRequest.FromString(body)
                    for rm in request.resource_metrics:
                        for sm in rm.scope_metrics:
                            for metric in sm.metrics:
                                remember_name(metric.name)
                    binary = True
            except (ValueError, TypeError, UnicodeDecodeError, RecursionError, DecodeError):
                await respond("400 Bad Request")
                return

            if names and not self._stopping:
                for name in sorted(names):
                    if len(self.metric_names) >= 8192:
                        break
                    self.metric_names.add(name)
                self.received_batches += 1
                self.last_received_at = datetime.now(UTC)
            await respond("200 OK", binary=binary)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Optional telemetry observation unavailable")
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).debug("Optional telemetry observation unavailable")
            finally:
                self._writers.discard(writer)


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
        try:
            observed = datetime.fromisoformat(last_iso)
            if observed.tzinfo is None or now.tzinfo is None or observed > now:
                raise ValueError("invalid observation time")
            age = (now - observed).total_seconds()
        except (ValueError, TypeError, OverflowError):
            per_source[src] = {"status": "STALE", "age_seconds": None, "consecutive_failures": fails}
            missing_or_stale.append(src)
            continue
        incomplete = src in state.log_incomplete_sources or src in state.airflow_incomplete_sources
        st = "STALE" if age > stale_after_seconds or fails >= 2 or incomplete else "FRESH"
        if st != "FRESH":
            missing_or_stale.append(src)
        per_source[src] = {"status": st, "age_seconds": round(max(0.0, age), 2), "consecutive_failures": fails}
        if incomplete:
            per_source[src]["evidence_incomplete"] = True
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
            if 300 <= r_h.status_code < 500:
                raise httpx.HTTPStatusError("health probe unavailable", request=r_h.request, response=r_h)
            body = r_h.json() if r_h.headers.get("content-type", "").startswith("application/json") else {}
            if not isinstance(body, dict):
                raise TypeError("invalid health payload")
            status_str = str(body.get("status", "")).lower()
            checks = body.get("checks")
            db_checks = checks.get("database:ping") if isinstance(checks, dict) else None
            db_statuses = ([str(check.get("status", "")).lower() if isinstance(check, dict) else ""
                            for check in db_checks] if isinstance(db_checks, list) else [])
            db_ok = False if "fail" in db_statuses else (True if db_statuses and all(x == "pass" for x in db_statuses) else None)
            snap["reachable"] = True
            snap["db_healthy"] = db_ok
            app_known = status_str in ("pass", "fail") or r_h.status_code >= 500
            if app_known and db_ok is not None:
                state.consecutive_failures[source] = 0
                state.last_success_by_source[source] = ts.isoformat()
            else:
                snap["collector_status"] = "INCOMPLETE_HEALTH"
                state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1

            if db_ok is False:
                # Attribute only a reported failing database ping, regardless
                # of the outer app status. A 503 alone cannot establish this.
                ev_db = _stable_id("gt-db-fail", pseq, ts.isoformat(), r_h.status_code)
                if state.remember(ev_db):
                    events.append(SecurityEventV2(
                        version=2, tenant=tenant, source=source, event_id=ev_db,
                        asset=db_asset, kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(lat_ms, 2), error_rate=1.0,
                    ))
            app_degraded = r_h.status_code >= 500 or lat_ms > 2000.0 or status_str == "fail"
            ev_app = _stable_id("gt-api", pseq, ts.isoformat(), r_h.status_code, round(lat_ms, 1), db_ok)
            if app_known and state.remember(ev_app):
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
                w_ok = 200 <= rw.status_code < 300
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
            if rh.status_code != 200:
                raise httpx.HTTPStatusError("health probe unavailable", request=rh.request, response=rh)
            body = rh.json()
            db_st = str(body.get("database", "unknown")).lower() if isinstance(body, dict) else "unknown"
            snap["reachable"] = True
            if db_st not in ("ok", "failing"):
                snap["collector_status"] = "INCOMPLETE_HEALTH"
                snap["datasources_skipped_reason"] = "database_health_unavailable"
                state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
                return events, snap
            snap["version"] = body.get("version")
            # A cached health response needs corroboration by the actual
            # read-only DB-backed organization probe. Transport failure or an
            # unexplained status does not identify the database as root cause.
            if db_st == "ok" and auth is not None:
                try:
                    r_org = await client.get("/api/org")
                    snap["org_status_code"] = r_org.status_code
                    if r_org.status_code in (401, 403):
                        raise PermissionError("organization probe not authorized")
                    if r_org.status_code != 200:
                        db_st = None
                        if r_org.status_code >= 500:
                            try:
                                details = r_org.json()
                            except (ValueError, TypeError):
                                details = None
                            if isinstance(details, dict):
                                message = details.get("message")
                                # Direct provider diagnostic, not generic HTTP
                                # 5xx: match explicit, unnegated database error
                                # statements and never emit the raw message.
                                explicit_db_failure = isinstance(message, str) and re.fullmatch(
                                    r"(?:database|postgres(?:ql)?)\s+(?:connection\s+(?:refused|failed|unavailable|timed out)|lookup\s+failed|unavailable)[.!]?",
                                    message.strip(), flags=re.IGNORECASE,
                                ) is not None
                                if details.get("database") == "failing" or explicit_db_failure:
                                    db_st = "failing"
                except PermissionError:
                    raise  # an authorization refusal is not DB failure evidence
                except Exception as org_exc:  # noqa: BLE001
                    snap["org_error"] = type(org_exc).__name__
                    db_st = None
            snap["database_status"] = db_st
            if db_st is None:
                snap["collector_status"] = "INCOMPLETE_HEALTH"
                state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            else:
                state.consecutive_failures[source] = 0
                state.last_success_by_source[source] = ts.isoformat()

            if db_st == "failing":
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
                snap["datasources_skipped_reason"] = "organization_probe_unavailable" if db_st is None else "server_or_database_unhealthy"
            else:
                for ds_asset, uid in (datasource_uids or {}).items():
                    d0 = time.perf_counter()
                    try:
                        rd = await client.get(f"/api/datasources/uid/{quote(uid, safe='')}/health")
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
        "oidc_latency_ms": None, "jwks_keys": None,
    }
    async with _collector_http_client(timeout=timeout_s) as client:
        t0 = time.perf_counter()
        try:
            rh = await client.get(f"{mgmt_url.rstrip('/')}/health/ready")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            if rh.status_code not in (200, 503):
                raise httpx.HTTPStatusError("readiness probe unavailable", request=rh.request, response=rh)
            body = rh.json() if rh.headers.get("content-type", "").startswith("application/json") else {}
            status = str(body.get("status", "")).upper() if isinstance(body, dict) else ""
            ready = rh.status_code == 200 and status == "UP"
            ready_known = ready or status == "DOWN"
            checks = body.get("checks", []) if isinstance(body, dict) else None
            checks_known = isinstance(checks, list) and all(isinstance(check, dict) for check in checks)
            db_statuses = [str(check.get("status", "")).upper() for check in checks
                           if "database" in str(check.get("name", "")).lower()] if checks_known else []
            db_failed = "DOWN" in db_statuses
            db_known = checks_known and all(value in ("UP", "DOWN") for value in db_statuses)
            snap["reachable"] = True
            snap["ready"] = ready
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
            realm_path = quote(realm, safe="")
            r_oidc = await client.get(f"{base_url.rstrip('/')}/realms/{realm_path}/.well-known/openid-configuration")
            o_ms = (time.perf_counter() - o0) * 1000.0
            snap["oidc_latency_ms"] = round(o_ms, 2)
            oidc_body = r_oidc.json() if r_oidc.status_code == 200 else None
            issuer = oidc_body.get("issuer") if isinstance(oidc_body, dict) else None
            oidc_ok = isinstance(issuer, str) and bool(issuer.strip())
            jwks_ok = False
            if oidc_ok:
                r_jwks = await client.get(f"{base_url.rstrip('/')}/realms/{realm_path}/protocol/openid-connect/certs")
                if r_jwks.status_code == 200:
                    jwks_body = r_jwks.json()
                    keys = jwks_body.get("keys") if isinstance(jwks_body, dict) else None
                    if isinstance(keys, list) and all(isinstance(key, dict) and isinstance(key.get("kty"), str) and key["kty"].strip() for key in keys):
                        snap["jwks_keys"] = len(keys)
                        jwks_ok = bool(keys)
            if ready_known and db_known and oidc_ok and jwks_ok:
                state.consecutive_failures[source] = 0
                state.last_success_by_source[source] = ts.isoformat()
            else:
                snap["collector_status"] = "INCOMPLETE_HEALTH"
                state.consecutive_failures[source] = state.consecutive_failures.get(source, 0) + 1
            app_bad = not ready or not oidc_ok or not jwks_ok or o_ms > 2000.0
            ev_app = _stable_id("kc-api", pseq, ts.isoformat(), ready, oidc_ok, jwks_ok, round(o_ms, 1))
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
        "api_latency_ms": None, "unassigned_shards": 0,
        **summarize_opensearch_nodes(None, {}),
    }
    async with _collector_http_client(base_url=base_url.rstrip("/"), timeout=timeout_s) as client:
        t0 = time.perf_counter()
        try:
            rh = await client.get("/_cluster/health")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            snap["api_latency_ms"] = round(lat_ms, 2)
            if rh.status_code != 200:
                raise httpx.HTTPStatusError("cluster probe unavailable", request=rh.request, response=rh)
            body = rh.json()
            st = str(body.get("status", "unknown")).lower()
            if st not in ("green", "yellow", "red"):
                raise ValueError("cluster status unavailable")
            snap["reachable"] = True
            snap["cluster_status"] = st
            snap["unassigned_shards"] = int(body.get("unassigned_shards", 0))
            state.consecutive_failures[source] = 0
            state.last_success_by_source[source] = ts.isoformat()

            stats_returned = False
            try:
                rs = await client.get("/_nodes/stats/jvm,fs,indices")
                if rs.status_code == 200:
                    stats_returned = True
                    snap.update(summarize_opensearch_nodes(rs.json(), body))
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).debug("Optional telemetry observation unavailable")
            node_bad = st == "red" or rh.status_code >= 500 or lat_ms > 2500.0
            jvm_sat = snap["jvm_heap_pct"] is not None and snap["jvm_heap_pct"] >= 92.0
            ev_nd = _stable_id("os-node", pseq, ts.isoformat(), st, round(lat_ms, 1), jvm_sat)
            # Preserve the health-only probe when optional stats are unavailable.
            # A partial node reply cannot establish recovery for missing peers.
            emit_node = node_bad or not stats_returned or snap["jvm_heap_pct"] is not None
            if emit_node and state.remember(ev_nd):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_nd,
                    asset=asset, kind="metric", observed=ts,
                    action="degradation" if node_bad else ("saturation" if jvm_sat else "recovery"),
                    outcome="failure" if node_bad else "success",
                    latency_ms=round(lat_ms, 2),
                    error_rate=1.0 if node_bad else 0.0,
                    memory_ratio=_bounded_ratio(snap["jvm_heap_pct"] / 100.0) if snap["jvm_heap_pct"] is not None else None,
                ))
            fs_bad = snap["fs_saturated"]
            ev_fs = _stable_id("os-fs", pseq, ts.isoformat(), fs_bad, snap["fs_used_ratio"])
            if snap["fs_used_ratio"] is not None and state.remember(ev_fs):
                events.append(SecurityEventV2(
                    version=2, tenant=tenant, source=source, event_id=ev_fs,
                    asset=storage_asset, kind="metric", observed=ts,
                    action="saturation" if fs_bad else "recovery",
                    outcome="failure" if fs_bad else "success",
                    memory_ratio=_bounded_ratio(snap["fs_used_ratio"]),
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
            sidecar_status = sidecar_ok_by_url.get(sidecar_url.rstrip("/"))
            if sidecar_status is not True:
                snap["state_probe"] = {"skipped": "sidecar_unhealthy" if sidecar_status is False else "sidecar_health_unknown"}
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
