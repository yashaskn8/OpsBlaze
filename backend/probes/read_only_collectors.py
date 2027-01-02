"""Read-only local operational evidence collectors with redaction and provenance."""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.evaluation.telemetry_benchmark import (
    MAX_SAMPLES,
    MetricScoreOverflow,
    sustained_shift_indicator_score,
)
from backend.investigator.evidence_model import (
    DEFAULT_FRESHNESS_SECONDS,
    OperationalEvidenceRecord,
    build_evidence_record,
    named_dependency_edges,
)
from backend.probes.bounded_http import (
    MAX_HTTP_BYTES,  # noqa: F401  (re-exported)
    fetch_bounded_json,
    parse_source_timestamp,
)

HEALTHY_STATUS_WORDS = frozenset({"ok", "healthy", "up", "pass", "ready"})
DEGRADED_STATUS_WORDS = frozenset({"degraded", "unhealthy", "error", "down", "fail"})
_BODY_TEXT_FIELDS = ("status", "version", "database", "dependency", "error", "config_version")


def classify_health(status_code: int, body: dict[str, Any] | None) -> tuple[str, str | None]:
    """Separate HTTP status from application health. Returns (HEALTHY|DEGRADED|UNKNOWN, reason).

    A healthy conclusion needs HTTP 200 plus an explicit, schema-valid health signal. Missing,
    ambiguous or conflicting signals are UNKNOWN, never healthy.
    """
    if status_code >= 500:
        return "DEGRADED", None
    if status_code != 200:
        return "UNKNOWN", "UNEXPECTED_STATUS"
    if body is None:
        return "UNKNOWN", "NO_VALID_BODY"
    signals: set[str] = set()
    flag = body.get("healthy")
    if isinstance(flag, bool):
        signals.add("HEALTHY" if flag else "DEGRADED")
    elif "healthy" in body:
        return "UNKNOWN", "INVALID_HEALTH"
    word = body.get("status")
    if "status" in body:
        if not isinstance(word, str):
            return "UNKNOWN", "INVALID_HEALTH"
        if word.lower() in HEALTHY_STATUS_WORDS:
            signals.add("HEALTHY")
        elif word.lower() in DEGRADED_STATUS_WORDS:
            signals.add("DEGRADED")
        else:
            return "UNKNOWN", "INVALID_HEALTH"
    if not signals:
        return "UNKNOWN", "NO_EXPLICIT_HEALTH"
    if len(signals) > 1:
        return "UNKNOWN", "CONFLICTING_HEALTH"
    return signals.pop(), None


async def collect_http_health(
    service: str,
    url: str,
    *,
    source_id: str = "http-health-collector",
    timeout_seconds: float = 2.0,
    now: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Read-only, bounded HTTP health observation against an authorized endpoint."""
    collected = (now or datetime.now(UTC)).astimezone(UTC)
    started = asyncio.get_running_loop().time()
    resp = await fetch_bounded_json(url, timeout_s=timeout_seconds)
    latency_ms = round((asyncio.get_running_loop().time() - started) * 1000.0, 2)

    def unavailable(reason: str) -> OperationalEvidenceRecord:
        return build_evidence_record(
            source_kind="service_health", target_service=service, source_id=source_id,
            observed_at=collected, ingested_at=collected, availability="UNAVAILABLE",
            freshness_window_seconds=freshness_window_seconds,
            payload={"reason": reason, "status_code": resp.status_code},
        )

    if resp.error == "SETUP" or (resp.error == "TIMEOUT" and resp.timeout_stage == "transport_setup"):
        return unavailable("COLLECTOR_SETUP")
    if resp.error in {"TRANSPORT", "TIMEOUT"} and resp.status_code is None:
        return build_evidence_record(
            source_kind="service_health", target_service=service, source_id=source_id,
            observed_at=collected, ingested_at=collected,
            freshness_window_seconds=freshness_window_seconds,
            payload={
                "status_code": None, "healthy": False, "health_state": "UNREACHABLE",
                "latency_ms": latency_ms,
                "transport_error": "Timeout" if resp.error == "TIMEOUT" else "Transport",
                "body_fields": {},
            },
        )
    if resp.status_code is None or resp.error in {"TRANSPORT", "TIMEOUT"}:
        return unavailable("INCOMPLETE_RESPONSE")
    state, reason = classify_health(resp.status_code, resp.body)
    if resp.error is not None and state != "DEGRADED":
        return unavailable(resp.error)
    if state == "UNKNOWN":
        return unavailable(reason or "AMBIGUOUS_HEALTH")
    body_fields: dict[str, Any] = {}
    observed = collected
    if resp.body is not None:
        for key in _BODY_TEXT_FIELDS:
            value = resp.body.get(key)
            if isinstance(value, str) and len(value) <= 64:
                body_fields[key] = value
        if isinstance(resp.body.get("healthy"), bool):
            body_fields["healthy"] = resp.body["healthy"]
        if "observed_at" in resp.body:
            ts, ts_error = parse_source_timestamp(resp.body["observed_at"], collected_at=collected)
            if ts is None:
                return unavailable(ts_error or "INVALID_TIMESTAMP")
            observed = ts
    return build_evidence_record(
        source_kind="service_health", target_service=service, source_id=source_id,
        observed_at=observed, ingested_at=collected,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "status_code": resp.status_code, "healthy": state == "HEALTHY", "health_state": state,
            "latency_ms": latency_ms, "transport_error": None, "body_fields": body_fields,
        },
    )


async def collect_postgres_observation(
    session: AsyncSession,
    service: str = "postgres",
    *,
    expected_database: str | None = None,
    source_id: str = "pg-stat-collector",
    now: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Strictly read-only PostgreSQL operational observation (pg_stat_activity & pg_locks).

    Binds observations to `current_database()`, verifies `expected_database` when provided, and
    separates database-specific counts from cluster-wide connection limits.
    """
    collected = (now or datetime.now(UTC)).astimezone(UTC)
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return build_evidence_record(
            source_kind="postgresql_observation",
            target_service=service,
            source_id=source_id,
            observed_at=collected,
            ingested_at=collected,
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
                        "current_database() AS db_name, "
                        "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS db_conns, "
                        "(SELECT count(*) FROM pg_stat_activity) AS cluster_conns, "
                        "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'active') AS active_conns, "
                        "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock') AS lock_waiting, "
                        "(SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                        " WHERE NOT l.granted AND d.datname = current_database()) AS db_ungranted_locks, "
                        "(SELECT count(*) FROM pg_locks WHERE NOT granted AND database IS NULL) AS shared_ungranted_locks, "
                        "(SELECT COALESCE(MAX(EXTRACT(EPOCH FROM (clock_timestamp() - state_change))), 0) "
                        " FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock') AS max_lock_wait_s, "
                        "(SELECT setting::int FROM pg_settings WHERE name = 'max_connections') AS max_conns"
                    )
                )
            ).one()
        actual_db = str(row.db_name or "")
        if expected_database is not None and actual_db != expected_database:
            return build_evidence_record(
                source_kind="postgresql_observation",
                target_service=service,
                source_id=source_id,
                observed_at=collected,
                ingested_at=collected,
                availability="UNAVAILABLE",
                freshness_window_seconds=freshness_window_seconds,
                payload={"reason": "DATABASE_MISMATCH"},
            )
        db_conns = int(row.db_conns or 0)
        cluster_conns = int(row.cluster_conns or db_conns)
        max_conns = max(1, int(row.max_conns or 100))
        lock_waiting = int(row.lock_waiting or 0)
        db_ungranted = int(row.db_ungranted_locks or 0)
        shared_ungranted = int(row.shared_ungranted_locks or 0)
        max_lock_wait_s = round(float(row.max_lock_wait_s or 0.0), 3)
        db_conn_util = round(db_conns / max_conns, 4)
        cluster_conn_util = round(cluster_conns / max_conns, 4)
        contended = lock_waiting > 0 or db_ungranted > 0 or cluster_conn_util >= 0.85
        return build_evidence_record(
            source_kind="postgresql_observation",
            target_service=service,
            source_id=source_id,
            observed_at=collected,
            ingested_at=collected,
            freshness_window_seconds=freshness_window_seconds,
            payload={
                "reachable": True,
                "database_name": actual_db,
                "stats_scope": "database_bound_plus_cluster_capacity",
                "total_connections": db_conns,
                "cluster_connections": cluster_conns,
                "active_connections": int(row.active_conns or 0),
                "max_connections": max_conns,
                "connection_utilization": db_conn_util,
                "cluster_connection_utilization": cluster_conn_util,
                "lock_waiting_queries": lock_waiting,
                "ungranted_locks": db_ungranted,
                "shared_ungranted_locks": shared_ungranted,
                "max_lock_wait_seconds": max_lock_wait_s,
                "contended": contended,
            },
        )
    except Exception as exc:  # noqa: BLE001 - never include credentials or DSNs
        return build_evidence_record(
            source_kind="postgresql_observation",
            target_service=service,
            source_id=source_id,
            observed_at=collected,
            ingested_at=collected,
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
    ingested_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Normalize and redact bounded structured application log summaries."""
    collected = (ingested_at or datetime.now(UTC)).astimezone(UTC)
    observed = (observed_at or collected).astimezone(UTC)
    source_total = len(entries)
    total = min(source_total, 500)
    error_count = 0
    categories: dict[str, int] = {}
    first_error_dt: datetime | None = None
    for entry in entries[:total]:
        level = str(entry.get("level", "")).upper()
        if level in {"ERROR", "CRITICAL", "FATAL"}:
            error_count += 1
            cat = str(entry.get("category") or entry.get("error_code") or "application_error")[:48]
            categories[cat] = categories.get(cat, 0) + 1
            if entry.get("timestamp") is not None:
                parsed_ts, _ = parse_source_timestamp(entry["timestamp"], collected_at=collected)
                if parsed_ts is not None and (first_error_dt is None or parsed_ts < first_error_dt):
                    first_error_dt = parsed_ts
    error_ratio = round(error_count / total, 4) if total > 0 else 0.0
    return build_evidence_record(
        source_kind="application_logs",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        ingested_at=collected,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "total_lines": total,
            "source_line_count": source_total,
            "truncated": source_total > total,
            "error_count": error_count,
            "error_ratio": error_ratio,
            "error_categories": dict(sorted(categories.items())),
            "first_error_timestamp": first_error_dt.isoformat() if first_error_dt is not None else None,
        },
    )


def _sampled_change_window(
    indicators: dict[str, tuple[list[float], list[float]]],
    times: tuple[datetime, ...] | list[datetime] | None,
    domain: str | None,
    observed: datetime,
    earliest: int | None,
) -> dict[str, Any]:
    """Bind a sampled detection position to supplied measurements, not probe wall time.

    The run's start is retrospective: the scorer uses the entire post block.
    Neither it nor the end of its persistence run is an online alert time.
    The first post sample is left-censored. Missing or irregular coordinates keep
    the numerical score available but cannot license a temporal assertion.
    """
    if (not isinstance(times, (list, tuple)) or not 2 <= len(times) <= MAX_SAMPLES
            or not isinstance(domain, str) or not 1 <= len(domain) <= 80
            or domain != domain.strip() or not domain.isprintable()
            or type(earliest) is not int or not 1 <= earliest < len(times)
            or any(len(post) != len(times) for _, post in indicators.values())
            or any(not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None for t in times)):
        return {}
    try:
        timeline = [t.astimezone(UTC) for t in times]
    except (ValueError, OverflowError):
        return {}
    cadence = timeline[1] - timeline[0]
    persistence = min(5, len(timeline))
    if (timeline[-1] > observed or not timedelta(0) < cadence <= timedelta(days=1)
            or any(b-a != cadence for a, b in zip(timeline, timeline[1:], strict=False))
            or earliest + persistence > len(timeline)):
        return {}
    return {"sampled_change_window": {
        "clock_domain": domain,
        "window_start": timeline[0].isoformat(),
        "window_end": timeline[-1].isoformat(),
        "prior_sample": timeline[earliest-1].isoformat(),
        "retrospective_run_start_sample": timeline[earliest].isoformat(),
        "run_end_sample": timeline[earliest+persistence-1].isoformat(),
        "sample_interval_microseconds": cadence // timedelta(microseconds=1),
        "offset_steps": earliest,
        "sample_count": len(times),
        "persistence_samples": persistence,
    }}


def collect_metrics_evidence(
    service: str,
    indicators: dict[str, tuple[list[float], list[float]]],
    *,
    source_id: str = "ts-metrics-collector",
    observed_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
    post_sample_times: tuple[datetime, ...] | list[datetime] | None = None,
    clock_domain: str | None = None,
) -> OperationalEvidenceRecord:
    """Score pre/post series, optionally binding detections to measured post samples.

    The optional clock domain denotes a declared common measurement timebase;
    it does not establish source authenticity, clock synchronization or fault onset.
    An explicit observation time must carry an offset. Never infer it from the
    collector host's timezone. Omitted time denotes a synchronous observation.
    """
    if observed_at is None:
        observed = datetime.now(UTC)
    elif (not isinstance(observed_at, datetime) or observed_at.tzinfo is None
          or observed_at.utcoffset() is None):
        raise ValueError("metric observed_at must be a timezone-aware datetime")
    else:
        observed = observed_at.astimezone(UTC)
    scored: dict[str, dict[str, Any]] = {}
    max_score = 0.0
    anomaly_score = 2.5
    out_of_range = 0
    earliest_onset: int | None = None
    for ind_name, (pre, post) in sorted(indicators.items()):
        if len(pre) < 3 or len(post) < 1:
            continue
        persistence = min(5, len(post))
        try:
            score, first_idx = sustained_shift_indicator_score(
                pre, post, persistence=persistence, threshold=3.5,
                relative_floor=0.05, floor=1e-6, early_weight=0.80, early_horizon=30,
            )
        except MetricScoreOverflow:
            out_of_range += 1
            continue
        # The scorer returns the number of possible windows when none qualify.
        # Such a series can have a large aggregate shift without an observed onset.
        offset = first_idx if score >= anomaly_score and 0 <= first_idx <= len(post) - persistence else None
        scored[ind_name] = {"score": round(score, 4), "onset_offset_steps": offset}
        max_score = max(max_score, score)
        if offset is not None and (earliest_onset is None or offset < earliest_onset):
            earliest_onset = offset
    if out_of_range and max_score < anomaly_score:
        # An unscorable series is neither normal nor negative evidence. Retain
        # usable scores for inspection but do not clear an incomplete probe.
        return build_evidence_record(
            source_kind="timeseries_metrics",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            freshness_window_seconds=freshness_window_seconds,
            availability="UNAVAILABLE",
            payload={
                "reason": "METRIC_SCORE_OUT_OF_RANGE",
                "indicator_scores": scored,
                "out_of_range_indicator_count": out_of_range,
            },
        )
    if not scored:
        return build_evidence_record(
            source_kind="timeseries_metrics",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            freshness_window_seconds=freshness_window_seconds,
            availability="MISSING",
            payload={"reason": "NO_SCORABLE_METRIC_SERIES"},
        )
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
            "anomalous": max_score >= anomaly_score,
            **(_sampled_change_window(indicators, post_sample_times, clock_domain, observed, earliest_onset)
               if not out_of_range else {}),
            **({"out_of_range_indicator_count": out_of_range} if out_of_range else {}),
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
        caller, callee = span.get("caller"), span.get("callee")
        if not isinstance(caller, str) or not isinstance(callee, str):
            continue
        caller, callee = caller.strip(), callee.strip()
        if not caller or not callee or caller == callee:
            continue
        edges.add((caller, callee))
        key = f"{caller}->{callee}"
        bucket = edge_stats.setdefault(key, {"calls": 0, "errors": 0, "max_latency_ms": None})
        bucket["calls"] += 1
        # Only an explicitly observed boolean failure can corroborate a cause.
        if span.get("error") is True:
            bucket["errors"] += 1
        # Missing duration does not invalidate an observed call or failure.
        raw_latency = span.get("latency_ms")
        if raw_latency is None or isinstance(raw_latency, bool):
            continue
        try:
            lat = float(raw_latency)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(lat) and lat >= 0 and (
            bucket["max_latency_ms"] is None or lat > bucket["max_latency_ms"]
        ):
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


_REQUEST_TRACE_FIELDS = frozenset({
    "trace_id", "span_id", "parent_span_id", "service", "started_ns", "ended_ns",
    "status_code", "outcome", "failed_dependency_span_ids", "contract_violations",
    "child_span_ids", "budget_ms",
})
_REQUEST_TRACE_REQUIRED = _REQUEST_TRACE_FIELDS - {"budget_ms"}


def collect_request_trace_evidence(
    service: str,
    spans: list[dict[str, Any]],
    *,
    source_id: str = "request-trace-collector",
    observed_at: datetime,
    ingested_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Collect one observed request tree, without inferring fault or completeness.

    Input is an already instrumented, authorized request, not a target to call.
    Do not truncate or merge traces, coerce types, accept arbitrary attributes,
    or promote unvalidated span relationships to the legacy topology summary.
    The request-origin analyzer must independently validate the entire roster.
    The normalized record's payload byte limit also applies to this collector.
    """
    if type(spans) is not list or not 1 <= len(spans) <= 64:
        raise ValueError("expected one bounded request trace")
    normalized: list[dict[str, Any]] = []

    def identifier(value: object) -> bool:
        return (type(value) is str and 1 <= len(value) <= 128
                and value == value.strip() and value.isprintable())

    for span in spans:
        if (type(span) is not dict or not _REQUEST_TRACE_REQUIRED <= span.keys()
                or not span.keys() <= _REQUEST_TRACE_FIELDS):
            raise ValueError("invalid request trace span fields")
        if (not all(identifier(span[k]) for k in ("trace_id", "span_id", "service"))
                or (span["parent_span_id"] is not None
                    and not identifier(span["parent_span_id"]))):
            raise ValueError("invalid request trace identity")
        for key in ("child_span_ids", "failed_dependency_span_ids"):
            values = span[key]
            if (type(values) is not list or len(values) > 64
                    or not all(identifier(value) for value in values)):
                raise ValueError("invalid request trace child roster")
        for key in ("started_ns", "ended_ns", "contract_violations"):
            if type(span[key]) is not int or not 0 <= span[key] <= 2**63 - 1:
                raise ValueError("invalid request trace count or clock")
        status = span["status_code"]
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise ValueError("invalid request trace status")
        if span["outcome"] not in ("local_exception", "dependency_rejection", "success", "other_failure"):
            raise ValueError("invalid request trace outcome")
        if "budget_ms" in span:
            budget = span["budget_ms"]
            if type(budget) not in (int, float) or not 0 < budget <= 86_400_000:
                raise ValueError("invalid request trace budget")
        normalized.append({**span, "child_span_ids": list(span["child_span_ids"]),
                           "failed_dependency_span_ids": list(span["failed_dependency_span_ids"])})
    return build_evidence_record(
        source_kind="distributed_traces",
        target_service=service,
        source_id=source_id,
        source_version="request-trace-v1",
        observed_at=observed_at,
        ingested_at=ingested_at,
        freshness_window_seconds=freshness_window_seconds,
        payload={"spans": normalized},
    )


def collect_change_evidence(
    service: str,
    *,
    change_detected: bool | None,
    change_type: str | None = "none",
    from_version: str | None = None,
    to_version: str | None = None,
    config_mismatch: bool | None = False,
    changed_at: datetime | None = None,
    source_id: str = "change-ledger-collector",
    observed_at: datetime | None = None,
    ingested_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Record deployment or configuration change provenance without turning missing flags into False."""
    collected = (ingested_at or datetime.now(UTC)).astimezone(UTC)
    observed = (observed_at or collected).astimezone(UTC)
    if change_detected is None and config_mismatch is None:
        return build_evidence_record(
            source_kind="deployment_config_change",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            ingested_at=collected,
            availability="UNAVAILABLE",
            freshness_window_seconds=freshness_window_seconds,
            payload={"reason": "MISSING_CHANGE_FLAGS"},
        )
    return build_evidence_record(
        source_kind="deployment_config_change",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        ingested_at=collected,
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
    clean_edges = sorted(named_dependency_edges(dependencies))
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
    cpu_utilization: float | None = None,
    memory_utilization: float | None = None,
    pool_utilization: float | None = None,
    queue_depth: int | None = None,
    queue_wait_ms: float | None = None,
    saturated: bool | None = None,
    source_id: str = "resource-queue-collector",
    observed_at: datetime | None = None,
    ingested_at: datetime | None = None,
    freshness_window_seconds: int = DEFAULT_FRESHNESS_SECONDS,
) -> OperationalEvidenceRecord:
    """Record bounded CPU/memory/pool/queue resource measurements without fabricating zeroes."""
    collected = (ingested_at or datetime.now(UTC)).astimezone(UTC)
    observed = (observed_at or collected).astimezone(UTC)
    measured = any(
        v is not None
        for v in (cpu_utilization, memory_utilization, pool_utilization, queue_depth, queue_wait_ms, saturated)
    )
    if not measured:
        return build_evidence_record(
            source_kind="resource_queue_metrics",
            target_service=service,
            source_id=source_id,
            observed_at=observed,
            ingested_at=collected,
            availability="UNAVAILABLE",
            freshness_window_seconds=freshness_window_seconds,
            payload={"reason": "NO_MEASUREMENTS"},
        )
    if saturated is not None:
        is_saturated: bool | None = bool(saturated)
    else:
        is_saturated = any((
            cpu_utilization is not None and cpu_utilization >= 0.85,
            memory_utilization is not None and memory_utilization >= 0.85,
            pool_utilization is not None and pool_utilization >= 0.85,
            queue_depth is not None and queue_depth >= 50,
            queue_wait_ms is not None and queue_wait_ms >= 2000.0,
        ))
    return build_evidence_record(
        source_kind="resource_queue_metrics",
        target_service=service,
        source_id=source_id,
        observed_at=observed,
        ingested_at=collected,
        freshness_window_seconds=freshness_window_seconds,
        payload={
            "cpu_utilization": round(float(cpu_utilization), 4) if cpu_utilization is not None else None,
            "memory_utilization": round(float(memory_utilization), 4) if memory_utilization is not None else None,
            "pool_utilization": round(float(pool_utilization), 4) if pool_utilization is not None else None,
            "queue_depth": int(queue_depth) if queue_depth is not None else None,
            "queue_wait_ms": round(float(queue_wait_ms), 2) if queue_wait_ms is not None else None,
            "saturated": is_saturated,
        },
    )
