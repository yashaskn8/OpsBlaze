"""Read-only local operational evidence collectors with redaction and provenance."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score
from backend.investigator.evidence_model import (
    DEFAULT_FRESHNESS_SECONDS,
    OperationalEvidenceRecord,
    build_evidence_record,
)

MAX_HTTP_BYTES = 4096


async def collect_http_health(
    service: str,
    url: str,
    *,
    source_id: str = "http-health-collector",
    timeout_seconds: float = 2.0,
    now: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Read-only HTTP health/readiness observation against loopback/authorized endpoint."""
    observed = (now or datetime.now(UTC)).astimezone(UTC)
    started = asyncio.get_running_loop().time()
    try:
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=timeout_seconds) as client:
            resp = await client.get(url)
        latency_ms = round((asyncio.get_running_loop().time() - started) * 1000.0, 2)
        body_raw = resp.content[:MAX_HTTP_BYTES].decode("utf-8", errors="replace")
        parsed_body: dict[str, Any] = {}
        try:
            parsed = json.loads(body_raw)
            if isinstance(parsed, dict):
                parsed_body = {
                    k: parsed[k]
                    for k in (
                        "status",
                        "healthy",
                        "version",
                        "database",
                        "dependency",
                        "error",
                        "config_version",
                        "observed_at",
                    )
                    if k in parsed
                }
        except ValueError:
            parsed_body = {}
        effective_observed = observed
        if isinstance(parsed_body.get("observed_at"), str):
            try:
                server_ts = datetime.fromisoformat(parsed_body["observed_at"].replace("Z", "+00:00")).astimezone(UTC)
                # Clamp to <= observed so a service cannot spoof freshness into the future.
                effective_observed = min(observed, server_ts)
            except ValueError:
                pass
        healthy = resp.status_code == 200 and parsed_body.get("status", "ok") not in {"degraded", "unhealthy", "error"}
        if parsed_body.get("healthy") is False:
            healthy = False
        return build_evidence_record(
            source_kind="service_health",
            target_service=service,
            source_id=source_id,
            observed_at=effective_observed,
            freshness_window_seconds=freshness_window_seconds,
            target_version=str(parsed_body["version"]) if "version" in parsed_body else None,
            payload={
                "status_code": resp.status_code,
                "healthy": healthy,
                "latency_ms": latency_ms,
                "transport_error": None,
                "body_fields": parsed_body,
            },
        )
    except httpx.HTTPError as exc:
        latency_ms = round((asyncio.get_running_loop().time() - started) * 1000.0, 2)
        return build_evidence_record(
            source_kind="service_health",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            freshness_window_seconds=freshness_window_seconds,
            payload={
                "status_code": None,
                "healthy": False,
                "latency_ms": latency_ms,
                "transport_error": type(exc).__name__,
                "body_fields": {},
            },
        )


async def collect_postgres_observation(
    session: AsyncSession,
    service: str = "postgres",
    *,
    source_id: str = "pg-stat-collector",
    now: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Strictly read-only PostgreSQL operational observation (pg_stat_activity & pg_locks)."""
    observed = (now or datetime.now(UTC)).astimezone(UTC)
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return build_evidence_record(
            source_kind="postgresql_observation",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            availability="UNAVAILABLE",
            freshness_window_seconds=freshness_window_seconds,
            payload={"reason": "non_postgresql_session"},
        )
    try:
        async with asyncio.timeout(2.0):
            row = (
                await session.execute(
                    text(
                        "SELECT "
                        "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS total_conns, "
                        "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'active') AS active_conns, "
                        "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock') AS lock_waiting, "
                        "(SELECT count(*) FROM pg_locks WHERE NOT granted) AS ungranted_locks, "
                        "(SELECT COALESCE(MAX(EXTRACT(EPOCH FROM (clock_timestamp() - state_change))), 0) "
                        " FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock') AS max_lock_wait_s, "
                        "(SELECT setting::int FROM pg_settings WHERE name = 'max_connections') AS max_conns"
                    )
                )
            ).one()
        total_conns = int(row.total_conns or 0)
        max_conns = max(1, int(row.max_conns or 100))
        lock_waiting = int(row.lock_waiting or 0)
        ungranted_locks = int(row.ungranted_locks or 0)
        max_lock_wait_s = round(float(row.max_lock_wait_s or 0.0), 3)
        conn_util = round(total_conns / max_conns, 4)
        contended = lock_waiting > 0 or ungranted_locks > 0 or conn_util >= 0.85
        return build_evidence_record(
            source_kind="postgresql_observation",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            freshness_window_seconds=freshness_window_seconds,
            payload={
                "reachable": True,
                "total_connections": total_conns,
                "active_connections": int(row.active_conns or 0),
                "max_connections": max_conns,
                "connection_utilization": conn_util,
                "lock_waiting_queries": lock_waiting,
                "ungranted_locks": ungranted_locks,
                "max_lock_wait_seconds": max_lock_wait_s,
                "contended": contended,
            },
        )
    except Exception as exc:  # noqa: BLE001
        return build_evidence_record(
            source_kind="postgresql_observation",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            availability="UNAVAILABLE",
            freshness_window_seconds=freshness_window_seconds,
            payload={"reachable": False, "error_class": type(exc).__name__},
        )


def collect_log_evidence(
    service: str,
    entries: list[dict[str, Any]],
    *,
    source_id: str = "app-log-collector",
    observed_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Normalize and redact bounded structured application log summaries."""
    observed = (observed_at or datetime.now(UTC)).astimezone(UTC)
    total = len(entries)
    error_count = 0
    categories: dict[str, int] = {}
    first_error_ts: str | None = None
    for entry in entries[:500]:
        level = str(entry.get("level", "")).upper()
        if level in {"ERROR", "CRITICAL", "FATAL"}:
            error_count += 1
            cat = str(entry.get("category") or entry.get("error_code") or "application_error")[:48]
            categories[cat] = categories.get(cat, 0) + 1
            ts = entry.get("timestamp")
            if isinstance(ts, str) and (first_error_ts is None or ts < first_error_ts):
                first_error_ts = ts
    error_ratio = round(error_count / total, 4) if total > 0 else 0.0
    return build_evidence_record(
        source_kind="application_logs",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "total_lines": total,
            "error_count": error_count,
            "error_ratio": error_ratio,
            "error_categories": dict(sorted(categories.items())),
            "first_error_timestamp": first_error_ts,
        },
    )


def collect_metrics_evidence(
    service: str,
    indicators: dict[str, tuple[list[float], list[float]]],
    *,
    source_id: str = "ts-metrics-collector",
    observed_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Score pre/post metric series with the frozen sustained_shift_indicator_score."""
    observed = (observed_at or datetime.now(UTC)).astimezone(UTC)
    scored: dict[str, dict[str, Any]] = {}
    max_score = 0.0
    earliest_onset: int | None = None
    for ind_name, (pre, post) in sorted(indicators.items()):
        if len(pre) < 3 or len(post) < 1:
            continue
        score, first_idx = sustained_shift_indicator_score(
            pre, post, persistence=min(5, len(post)), threshold=3.5,
            relative_floor=0.05, floor=1e-6, early_weight=0.80, early_horizon=30,
        )
        scored[ind_name] = {"score": round(score, 4), "onset_offset_steps": first_idx}
        if score > max_score:
            max_score = score
        if score >= 2.0 and (earliest_onset is None or first_idx < earliest_onset):
            earliest_onset = first_idx
    return build_evidence_record(
        source_kind="timeseries_metrics",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "indicator_scores": scored,
            "max_shift_score": round(max_score, 4),
            "earliest_onset_offset": earliest_onset,
            "anomalous": max_score >= 2.5,
        },
    )


def collect_trace_evidence(
    service: str,
    spans: list[dict[str, Any]],
    *,
    source_id: str = "trace-collector",
    observed_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Summarize directed trace edges, error counts, and latency per callee."""
    observed = (observed_at or datetime.now(UTC)).astimezone(UTC)
    edge_stats: dict[str, dict[str, Any]] = {}
    edges: set[tuple[str, str]] = set()
    for span in spans[:2000]:
        caller = str(span.get("caller", "")).strip()
        callee = str(span.get("callee", "")).strip()
        if not caller or not callee or caller == callee:
            continue
        edges.add((caller, callee))
        key = f"{caller}->{callee}"
        bucket = edge_stats.setdefault(key, {"calls": 0, "errors": 0, "max_latency_ms": 0.0})
        bucket["calls"] += 1
        if span.get("error"):
            bucket["errors"] += 1
        lat = float(span.get("latency_ms", 0.0))
        if lat > bucket["max_latency_ms"]:
            bucket["max_latency_ms"] = round(lat, 2)
    return build_evidence_record(
        source_kind="distributed_traces",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "edges": [[c, d] for c, d in sorted(edges)],
            "edge_stats": edge_stats,
        },
    )


def collect_change_evidence(
    service: str,
    *,
    change_detected: bool,
    change_type: str = "none",
    from_version: str | None = None,
    to_version: str | None = None,
    config_mismatch: bool = False,
    changed_at: datetime | None = None,
    source_id: str = "change-ledger-collector",
    observed_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Record deployment or configuration change provenance."""
    observed = (observed_at or datetime.now(UTC)).astimezone(UTC)
    return build_evidence_record(
        source_kind="deployment_config_change",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        target_version=to_version,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "change_detected": change_detected,
            "change_type": change_type,
            "from_version": from_version,
            "to_version": to_version,
            "config_mismatch": config_mismatch,
            "changed_at": changed_at.astimezone(UTC).isoformat() if changed_at else None,
        },
    )


def collect_dependency_evidence(
    service: str,
    dependencies: list[list[str]],
    *,
    source_id: str = "dependency-catalog",
    observed_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Record validated directed [caller, dependency] edges."""
    observed = (observed_at or datetime.now(UTC)).astimezone(UTC)
    clean_edges = sorted({(str(a), str(b)) for a, b in dependencies if a and b and a != b})
    return build_evidence_record(
        source_kind="service_dependencies",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        freshness_window_seconds=freshness_window_seconds,
        payload={"edges": [[a, b] for a, b in clean_edges]},
    )


def collect_resource_queue_evidence(
    service: str,
    *,
    cpu_utilization: float = 0.0,
    memory_utilization: float = 0.0,
    pool_utilization: float = 0.0,
    queue_depth: int = 0,
    queue_wait_ms: float = 0.0,
    saturated: bool | None = None,
    source_id: str = "resource-queue-collector",
    observed_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Record bounded CPU/memory/pool/queue resource measurements."""
    observed = (observed_at or datetime.now(UTC)).astimezone(UTC)
    is_saturated = saturated if saturated is not None else (
        cpu_utilization >= 0.85 or memory_utilization >= 0.85
        or pool_utilization >= 0.85 or queue_depth >= 50 or queue_wait_ms >= 2000.0
    )
    return build_evidence_record(
        source_kind="resource_queue_metrics",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "cpu_utilization": round(float(cpu_utilization), 4),
            "memory_utilization": round(float(memory_utilization), 4),
            "pool_utilization": round(float(pool_utilization), 4),
            "queue_depth": int(queue_depth),
            "queue_wait_ms": round(float(queue_wait_ms), 2),
            "saturated": bool(is_saturated),
        },
    )
