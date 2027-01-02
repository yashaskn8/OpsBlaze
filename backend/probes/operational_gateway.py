"""Governed read-only operational probes enforcing gateway budgets, capabilities, and provenance.

Lifecycle (all external I/O happens outside database write transactions):
1. Reserve: one short transaction validates tenant/incident/target/step/budget/capability/rate and
   in-flight concurrency, then commits a RESERVED ProbeCall that acts as a time-limited lease.
2. Collect: bounded read-only observation (HTTP / PostgreSQL) under a total deadline.
3. Publish: one short transaction re-validates authority (incident state, capability, target
   registration and revision), then persists SHA-256 Evidence and finalizes the ProbeCall exactly
   once. A late or unauthorized result is recorded as a non-authoritative UNAVAILABLE observation.
Abandoned reservations are terminalized by `recover_abandoned_reservations` without re-running the probe.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.adapters.simulator import utc
from backend.models import Evidence, Incident, ProbeCall, ProbeCapability
from backend.probes.bounded_http import fetch_bounded_json, parse_source_timestamp
from backend.probes.gateway import (
    EVIDENCE_RETENTION_DAYS,
    ProbeDenied,
    ProbeResult,
    classify_evidence_freshness,
    redact_evidence_excerpt,
)
from backend.probes.operational_targets import (
    OperationalTargetConfig,
    RuntimeDiagnosticsSource,
    compact_bounded_queue_measurement,
    get_operational_target,
    parse_compact_postgres_terminal,
    parse_compact_runtime_trial,
    parse_compact_sqlite_terminal,
    parse_loaded_revision,
    parse_runtime_source_location,
    runtime_diagnostic_fields_valid,
)
from backend.probes.read_only_collectors import (
    collect_http_health,
    collect_postgres_observation,
)
from backend.settings import get_settings

OPS_CATALOG_VERSION = "ops-catalog-v1"
OPS_SOURCE_VERSION = "ops-collector-v2"
MAX_OPS_EXCERPT_BYTES = 512
LEASE_GRACE_SECONDS = 5.0
RESERVATION_WAIT_SECONDS = 2.0
TENANT_MAX_INFLIGHT = 16
BLOCKED_INCIDENT_STATES = frozenset({"CANCEL_REQUESTED", "CANCELLED", "FAILED", "VERIFIED", "NEEDS_REVIEW"})
_TENANT_LOCK_NAMESPACE = 0x4F50_5301

_HEALTH_CODE = {"HEALTHY": "H", "DEGRADED": "D", "UNREACHABLE": "X"}
_LOG_ERROR_LEVELS = frozenset({"ERROR", "CRITICAL", "FATAL", "ALERT", "EMERGENCY", "EMERG", "PANIC"})
_LOG_OTHER_LEVELS = frozenset({"TRACE", "DEBUG", "INFO", "NOTICE", "WARN", "WARNING"})
OPS_KIND = {
    "ops.health": "service_health",
    "ops.dependencies": "service_dependencies",
    "ops.postgres": "postgresql_observation",
    "ops.config": "deployment_config_change",
    "ops.resources": "resource_queue_metrics",
    "ops.logs": "application_logs",
    "ops.runtime": "runtime_diagnostics",
}


def _entry(catalog_id: str, timeout_ms: int, cost: int) -> dict[str, Any]:
    return {
        "catalog_id": catalog_id, "catalog_version": OPS_CATALOG_VERSION, "read_only": True,
        "max_calls_per_incident": 2, "timeout_ms": timeout_ms, "max_response_bytes": MAX_OPS_EXCERPT_BYTES,
        "max_concurrent_per_target": 4, "rate_limit_per_minute": 60, "cost_units": cost,
    }


OPERATIONAL_PROBE_CATALOG: dict[str, dict[str, Any]] = {
    "ops.health": _entry("ops.health", 2000, 1),
    "ops.dependencies": _entry("ops.dependencies", 1000, 1),
    "ops.config": _entry("ops.config", 2000, 1),
    "ops.resources": _entry("ops.resources", 2000, 2),
    "ops.logs": _entry("ops.logs", 2000, 2),
    "ops.postgres": _entry("ops.postgres", 2000, 3),
    "ops.runtime": _entry("ops.runtime", 2000, 1),
}
OPERATIONAL_PROBES: frozenset[str] = frozenset(OPERATIONAL_PROBE_CATALOG)


class _Saturated(Exception):
    """In-flight concurrency limit reached; the reservation transaction is rolled back."""


class _Reservation:
    def __init__(self, call_id: UUID, max_bytes: int, timeout_ms: int, step_no: int,
                 capability_binding: tuple[Any, ...] | None = None) -> None:
        self.call_id, self.max_bytes, self.timeout_ms, self.step_no = call_id, max_bytes, timeout_ms, step_no
        self.capability_binding = capability_binding


def _capability_binding(cap: ProbeCapability) -> tuple[Any, ...]:
    # Counters may legitimately change for later sequential steps, but the
    # authorization identity, version and granted limits cannot change under
    # an already reserved call.
    return (cap.id, cap.catalog_version, cap.version, cap.max_calls,
            cap.max_response_bytes, cap.timeout_ms, utc(cap.expires_at))


def _ms(ts: datetime) -> int:
    return int(ts.timestamp() * 1000)


def _target_hash(target_id: str) -> str:
    return hashlib.sha256(target_id.encode("utf-8")).hexdigest()[:12]


def _unavailable(catalog_id: str, reason: str) -> dict[str, Any]:
    return {"kind": OPS_KIND[catalog_id], "status": "UNAVAILABLE", "why": reason}


def _build_excerpt(
    payload: dict[str, Any], *, catalog_id: str, target_id: str, revision: str,
    observed: datetime, collected: datetime, max_bytes: int,
) -> tuple[str, bool]:
    """Serialize the observation with its binding metadata inside the digested text.

    The metadata (source observation time, collection time, target digest, target-config revision)
    is part of the excerpt, so the stored SHA-256 binds it. Returns (excerpt, ok); oversized
    payloads degrade to an explicit TRUNCATED marker rather than a silently shortened prefix.
    """
    meta = {"c": _ms(collected), "o": _ms(observed), "r": revision, "t": _target_hash(target_id)}

    def dump(body: dict[str, Any]) -> str:
        return json.dumps({"_m": meta, **body}, sort_keys=True, separators=(",", ":"), allow_nan=False)

    raw = dump(payload)
    if len(raw.encode("utf-8")) > max_bytes and catalog_id == "ops.runtime" and "source_location" in payload:
        # An optional breadcrumb must not invalidate the runtime measurement.
        raw = dump({key: value for key, value in payload.items() if key != "source_location"})
    ok = len(raw.encode("utf-8")) <= max_bytes
    if not ok:
        raw = dump({"kind": OPS_KIND[catalog_id], "status": "TRUNCATED"})
    try:
        excerpt, _ = redact_evidence_excerpt(raw, max_bytes=max_bytes)
    except ProbeDenied:
        excerpt, ok = dump({"kind": OPS_KIND[catalog_id], "status": "DENIED_OVERSIZED"}), False
        if len(excerpt.encode("utf-8")) > max_bytes:
            raise ProbeDenied("operational capability cannot encode bounded evidence") from None
    return excerpt, ok


def project_runtime_source_location(row: Evidence) -> dict[str, Any] | None:
    """Project an advisory source link from a scoped current runtime receipt."""
    if (row.source != "ops.runtime" or row.source_version != OPS_SOURCE_VERSION or row.validity != "VALID"
            or hashlib.sha256(row.redacted_excerpt.encode("utf-8")).hexdigest() != row.sha256):
        return None
    try:
        body = json.loads(row.redacted_excerpt)
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("kind") != OPS_KIND["ops.runtime"]:
        return None
    location = parse_runtime_source_location(body.get("source_location"))
    if location is None:
        return None
    target = get_operational_target(row.tenant_id, row.target_id)
    source = target.runtime_diagnostics if target is not None else None
    meta = body.get("_m")
    if (target is None or source is None or not isinstance(meta, dict)
            or meta.get("t") != _target_hash(row.target_id) or meta.get("r") != target.revision
            or body.get("service") != source.service or location != source.source_location):
        return None
    return {
        **asdict(location), "status": "RUNTIME_LOCATION_ONLY",
        "href": f"https://github.com/{location.repository}/blob/{location.commit}/{location.path}#L{location.line}",
    }


def _number(data: dict[str, Any], key: str, *, lo: float, hi: float | None) -> float | None:
    """Return a validated finite number, None when absent. Raises ValueError when present but invalid."""
    if key not in data or data[key] is None:
        return None
    value = data[key]
    if type(value) not in (int, float):
        raise ValueError(key)
    try:
        finite = math.isfinite(value)
    except OverflowError as exc:
        raise ValueError(key) from exc
    if not finite:
        raise ValueError(key)
    if value < lo or (hi is not None and value > hi):
        raise ValueError(key)
    return float(value)


def _authorized_service(data: dict[str, Any], target_cfg: OperationalTargetConfig) -> str | None:
    svc = data.get("service")
    return svc if isinstance(svc, str) and svc in target_cfg.services else None


async def _fetch_object(url: str | None, timeout_s: float) -> tuple[dict[str, Any] | None, str]:
    if not url:
        return None, "NOT_CONFIGURED"
    resp = await fetch_bounded_json(url, timeout_s=timeout_s)
    if resp.error is not None:
        return None, resp.error
    if resp.status_code != 200 or resp.body is None:
        return None, "UNEXPECTED_STATUS"
    return resp.body, ""


def _source_time(body: dict[str, Any], collected: datetime) -> tuple[datetime, str | None]:
    if "observed_at" not in body:
        return collected, None
    ts, err = parse_source_timestamp(body["observed_at"], collected_at=collected)
    return (ts, None) if ts is not None else (collected, err or "INVALID_TIMESTAMP")


async def _collect_postgres(
    sessions: async_sessionmaker[AsyncSession], catalog_id: str, cfg: OperationalTargetConfig, collected: datetime,
) -> tuple[dict[str, Any], str, datetime]:
    if not cfg.postgres_service or not cfg.postgres_database:
        return _unavailable(catalog_id, "NOT_CONFIGURED"), "INVALID", collected
    engine = None
    maker = sessions
    try:
        if cfg.postgres_dsn_env:
            dsn = os.environ.get(cfg.postgres_dsn_env, "")
            if not dsn:
                return _unavailable(catalog_id, "NO_CREDENTIAL"), "INVALID", collected
            engine = create_async_engine(dsn, pool_size=1, max_overflow=0)
            maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as read_session:
            rec = await collect_postgres_observation(
                read_session, cfg.postgres_service, expected_database=cfg.postgres_database, now=collected,
            )
    except Exception as exc:  # noqa: BLE001 - class name only; never echo DSNs
        return _unavailable(catalog_id, type(exc).__name__[:24]), "INVALID", collected
    finally:
        if engine is not None:
            await engine.dispose()
    if rec.availability != "OBSERVED":
        return _unavailable(catalog_id, str(rec.payload.get("reason", "UNAVAILABLE"))[:24]), "INVALID", collected
    p = rec.payload
    return (
        {
            "kind": "postgresql_observation", "service": cfg.postgres_service,
            "ok": not bool(p["contended"]), "lw": int(p["lock_waiting_queries"]),
            "ug": int(p["ungranted_locks"]), "mw": float(p["max_lock_wait_seconds"]),
            "cu": float(p["connection_utilization"]), "sc": "shared_cluster",
        },
        "VALID", collected,
    )


def _runtime_trial(data: dict[str, Any], source: RuntimeDiagnosticsSource) -> dict[str, Any] | None:
    contract = source.functional_contract
    row = data.get("functional_observation")
    if contract is None or not isinstance(row, dict) or set(row) != {
        "trial_id", "operation", "operator", "operands", "actual",
    }:
        return None
    operands = row["operands"]
    if (row["operation"] != contract.operation or row["operator"] != contract.operator
            or not isinstance(operands, list)
            or any(type(x) is not int for x in operands) or tuple(operands) != contract.operands):
        return None
    trial = parse_compact_runtime_trial({"id": row["trial_id"], "actual": row["actual"]})
    return {"id": trial.trial_id, "actual": trial.actual} if trial is not None else None


def _runtime_sqlite_terminal(data: dict[str, Any], source: RuntimeDiagnosticsSource) -> dict[str, Any] | None:
    profile = source.sqlite_operation_profile
    row = data.get("sqlite_terminal_observation")
    if profile is None or not isinstance(row, dict) or set(row) != {
        "trial_id", "operation", "database_engine", "outcome", "sqlite_errorcode", "exception_type",
    }:
        return None
    if row["operation"] != profile.operation or row["database_engine"] != "sqlite":
        return None
    terminal = parse_compact_sqlite_terminal({
        "id": row["trial_id"], "outcome": row["outcome"], "code": row["sqlite_errorcode"],
        "exception_type": row["exception_type"],
    })
    return ({"id": terminal.trial_id, "outcome": terminal.outcome, "code": terminal.code,
             "exception_type": terminal.exception_type}
            if terminal is not None else None)


def _runtime_postgres_terminal(data: dict[str, Any], source: RuntimeDiagnosticsSource) -> dict[str, Any] | None:
    profile = source.postgres_operation_profile
    row = data.get("postgres_terminal_observation")
    if profile is None or not isinstance(row, dict) or set(row) != {
        "trial_id", "operation", "database_engine", "outcome", "sqlstate", "exception_type",
    }:
        return None
    if row["operation"] != profile.operation or row["database_engine"] != "postgres":
        return None
    terminal = parse_compact_postgres_terminal({
        "id": row["trial_id"], "outcome": row["outcome"], "sqlstate": row["sqlstate"],
        "exception_type": row["exception_type"],
    })
    return ({"id": terminal.trial_id, "outcome": terminal.outcome, "sqlstate": terminal.sqlstate,
             "exception_type": terminal.exception_type}
            if terminal is not None else None)


async def _collect_operational_payload(
    sessions: async_sessionmaker[AsyncSession], catalog_id: str, cfg: OperationalTargetConfig,
    collected: datetime, timeout_ms: int,
) -> tuple[dict[str, Any], str, datetime]:
    """One bounded read-only collector. Returns (compact payload, validity, source observation time)."""
    timeout_s = max(0.2, min(5.0, timeout_ms / 1000.0))
    bad = (_unavailable(catalog_id, "MALFORMED"), "INVALID", collected)

    if catalog_id == "ops.health":
        names = sorted(cfg.health_endpoints)
        recs = await asyncio.gather(*(
            collect_http_health(n, cfg.health_endpoints[n], timeout_seconds=timeout_s, now=collected) for n in names
        ))
        services: dict[str, dict[str, Any]] = {}
        oldest = collected
        for name, rec in zip(names, recs, strict=True):
            p = rec.payload
            if rec.availability != "OBSERVED":
                entry: dict[str, Any] = {"s": "U", "r": str(p.get("reason", "UNKNOWN"))[:24]}
            else:
                entry = {"s": _HEALTH_CODE[p["health_state"]], "l": round(float(p["latency_ms"]), 1)}
                if p.get("transport_error"):
                    entry["x"] = p["transport_error"]
                for src, dst in (("database", "db"), ("dependency", "dep"), ("error", "e")):
                    if p["body_fields"].get(src):
                        entry[dst] = p["body_fields"][src][:32]
                if rec.observed_at != collected:
                    entry["o"] = _ms(rec.observed_at)
                    oldest = min(oldest, rec.observed_at)
            if p.get("status_code") is not None:
                entry["c"] = p["status_code"]
            services[name] = entry
        return {"kind": "service_health", "services": services}, "VALID", oldest

    if catalog_id == "ops.dependencies":
        return (
            {"kind": "service_dependencies", "prov": "registry", "edges": [list(e) for e in cfg.dependencies]},
            "VALID", collected,
        )

    if catalog_id == "ops.postgres":
        return await _collect_postgres(sessions, catalog_id, cfg, collected)

    if catalog_id == "ops.runtime":
        source = cfg.runtime_diagnostics
        if source is None:
            return _unavailable(catalog_id, "NOT_CONFIGURED"), "INVALID", collected
        data, err = await _fetch_object(source.endpoint, timeout_s)
        if data is None:
            return _unavailable(catalog_id, err), "INVALID", collected
        if data.get("service") != source.service:
            return _unavailable(catalog_id, "SERVICE_NOT_AUTHORIZED"), "INVALID", collected
        observed, ts_err = parse_source_timestamp(data.get("observed_at"), collected_at=collected, max_skew_seconds=5)
        if observed is None:
            return _unavailable(catalog_id, ts_err or "INVALID_TIMESTAMP"), "INVALID", collected
        running, schema = data.get("process_running"), data.get("schema_present")
        trial = _runtime_trial(data, source)
        sqlite_terminal = _runtime_sqlite_terminal(data, source)
        postgres_terminal = _runtime_postgres_terminal(data, source)
        if (not runtime_diagnostic_fields_valid(running, schema, source.database_engine)
                or (running is None and schema is None and trial is None
                    and sqlite_terminal is None and postgres_terminal is None)):
            return bad
        payload: dict[str, Any] = {
            "kind": "runtime_diagnostics", "service": source.service, "process_running": running,
            "schema_present": schema, "database_engine": source.database_engine,
        }
        if source.functional_contract is not None:
            payload["trial"] = trial
        if source.sqlite_operation_profile is not None:
            payload["sqlite_terminal"] = sqlite_terminal
        if source.postgres_operation_profile is not None:
            payload["postgres_terminal"] = postgres_terminal
        if (source.source_location is not None
                and parse_runtime_source_location(data.get("source_frame")) == source.source_location):
            payload["source_location"] = asdict(source.source_location)
        return payload, "VALID", observed

    endpoint = {"ops.config": cfg.config_endpoint, "ops.resources": cfg.resources_endpoint, "ops.logs": cfg.logs_endpoint}
    data, err = await _fetch_object(endpoint.get(catalog_id), timeout_s)
    if data is None:
        return _unavailable(catalog_id, err), "INVALID", collected
    svc = _authorized_service(data, cfg)
    observed, ts_err = _source_time(data, collected)
    if svc is None:
        return _unavailable(catalog_id, "SERVICE_NOT_AUTHORIZED"), "INVALID", collected
    if ts_err is not None:
        return _unavailable(catalog_id, ts_err), "INVALID", collected

    try:
        if catalog_id == "ops.config":
            profile = cfg.config_measurement_profile
            if profile is not None:
                if svc != profile.service:
                    return _unavailable(catalog_id, "SERVICE_NOT_AUTHORIZED"), "INVALID", collected
                # This profile requires an actual source clock and loaded
                # identity. Older endpoints' reported flags and desired labels
                # are not the declared comparison contract.
                if "observed_at" not in data:
                    return _unavailable(catalog_id, "MISSING_TIMESTAMP"), "INVALID", collected
                loaded = parse_loaded_revision(data.get("loaded_revision"))
                if loaded is None:
                    return bad
                return ({
                    "kind":"deployment_config_change", "service":svc,
                    "cp":profile.profile, "pr":profile.expected_revision, "lr":loaded,
                    "mismatch":profile.expected_revision != loaded,
                }, "VALID", observed)
            changed, mismatch = data.get("change_detected"), data.get("config_mismatch")
            if not isinstance(changed, bool) or not isinstance(mismatch, bool):
                return bad
            out: dict[str, Any] = {"kind": "deployment_config_change", "service": svc, "changed": changed, "mismatch": mismatch}
            for src, dst in (("change_type", "ct"), ("pinned_version", "from"), ("current_version", "to")):
                if data.get(src) is not None:
                    if not isinstance(data[src], str) or len(data[src]) > 32:
                        return bad
                    out[dst] = data[src]
            if data.get("changed_at") is not None:
                changed_at, ca_err = parse_source_timestamp(data["changed_at"], collected_at=collected)
                if changed_at is None:
                    return _unavailable(catalog_id, ca_err or "INVALID_TIMESTAMP"), "INVALID", collected
                out["ca"] = changed_at.isoformat()
            return out, "VALID", observed

        if catalog_id == "ops.resources":
            profile = cfg.resource_measurement_profile
            queue_values = None
            if profile is not None:
                if svc != profile.service:
                    return _unavailable(catalog_id, "SERVICE_NOT_AUTHORIZED"), "INVALID", collected
                queue_values = compact_bounded_queue_measurement(data)
                if queue_values is None:
                    return bad
            vals = {
                "cpu": _number(data, "cpu_utilization", lo=0.0, hi=1.0),
                "mem": _number(data, "memory_utilization", lo=0.0, hi=1.0),
                "pool": _number(data, "pool_utilization", lo=0.0, hi=1.0),
                "qd": _number(data, "queue_depth", lo=0.0, hi=2**53 - 1),
                "qw": _number(data, "queue_wait_ms", lo=0.0, hi=None),
            }
            measured = {k: v for k, v in vals.items() if v is not None}
            if "qd" in measured and not measured["qd"].is_integer():
                return bad
            if not measured:
                return _unavailable(catalog_id, "NO_MEASUREMENTS"), "INVALID", collected
            saturated = any((
                measured.get("cpu", 0.0) >= 0.85, measured.get("mem", 0.0) >= 0.85, measured.get("pool", 0.0) >= 0.85,
                measured.get("qd", 0.0) >= 50, measured.get("qw", 0.0) >= 2000.0,
            ))
            compact = {k: (int(v) if k == "qd" else round(v, 4)) for k, v in measured.items()}
            if queue_values is not None:
                saturated |= queue_values["qd"] == queue_values["qc"]
                # Preserve measured positive wait rather than rounding a
                # sub-millisecond failure to fabricated zero.
                compact.update(queue_values)
            return {"kind": "resource_queue_metrics", "service": svc, "sat": saturated, **compact}, "VALID", observed

        entries = data.get("entries")
        if not isinstance(entries, list) or len(entries) > 500 or not all(isinstance(e, dict) for e in entries):
            return bad
        errors, cats, first_err = 0, {}, None
        for e in entries:
            ts = None
            if e.get("timestamp") is not None:
                ts, ts_e = parse_source_timestamp(e["timestamp"], collected_at=collected)
                if ts is None:
                    return _unavailable(catalog_id, ts_e or "INVALID_TIMESTAMP"), "INVALID", collected
            level = e.get("level")
            if not isinstance(level, str):
                return bad
            level = level.upper()
            if level not in _LOG_ERROR_LEVELS and level not in _LOG_OTHER_LEVELS:
                # An untyped log is not a known non-error. Reject the
                # complete rate rather than fabricate a clean denominator.
                return bad
            if level in _LOG_ERROR_LEVELS:
                errors += 1
                cat = str(e.get("category") or e.get("error_code") or "application_error")[:32]
                cats[cat] = cats.get(cat, 0) + 1
                if ts is not None and (first_err is None or ts < first_err):
                    first_err = ts
        top = dict(sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))[:4])
        out = {"kind": "application_logs", "service": svc, "total": len(entries), "errors": errors,
               "ratio": round(errors / len(entries), 4) if entries else 0.0, "cats": top}
        if first_err is not None:
            out["ft"] = first_err.isoformat()
        return out, "VALID", observed
    except ValueError:
        return bad


async def _reserve(
    sessions: async_sessionmaker[AsyncSession], tenant_id: str, incident_id: UUID, step_no: int,
    catalog_id: str, cfg: OperationalTargetConfig, observed: datetime,
) -> ProbeResult | _Reservation:
    meta = OPERATIONAL_PROBE_CATALOG[catalog_id]
    probe_limit = get_settings().max_probe_calls_per_incident
    lease_cutoff = observed - timedelta(seconds=meta["timeout_ms"] / 1000.0 + LEASE_GRACE_SECONDS + 0.5)
    async with sessions() as session, session.begin():
        if session.get_bind().dialect.name == "postgresql":
            # Short per-tenant critical section: count in-flight leases and insert atomically.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:ns, hashtext(:tenant))"),
                {"ns": _TENANT_LOCK_NAMESPACE, "tenant": tenant_id},
            )
        incident = await session.scalar(
            select(Incident).where(Incident.id == incident_id, Incident.tenant_id == tenant_id).with_for_update()
        )
        if incident is None or incident.target_id != cfg.target_id:
            raise ProbeDenied("incident not found in tenant or target mismatch")
        recorded = await session.scalar(
            select(ProbeCall).where(ProbeCall.incident_id == incident_id, ProbeCall.step_no == step_no)
        )
        if recorded is not None:
            return await _replay_recorded(session, recorded, incident, tenant_id, incident_id, catalog_id)

        if incident.status_projection in BLOCKED_INCIDENT_STATES:
            raise ProbeDenied("incident is no longer investigable")
        current = get_operational_target(tenant_id, cfg.target_id)
        if current != cfg:
            raise ProbeDenied("operational target registration changed")
        if step_no != incident.probe_used + 1:
            raise ProbeDenied("new probes must use the next sequential step")
        if incident.probe_used >= probe_limit:
            raise ProbeDenied("durable probe budget exhausted")

        inflight = (
            select(func.count(ProbeCall.id)).join(Incident, Incident.id == ProbeCall.incident_id)
            .where(Incident.tenant_id == tenant_id, ProbeCall.outcome == "RESERVED", ProbeCall.created_at >= lease_cutoff)
        )
        if int(await session.scalar(inflight) or 0) >= TENANT_MAX_INFLIGHT or int(await session.scalar(
            inflight.where(Incident.target_id == cfg.target_id, ProbeCall.catalog_id == catalog_id)
        ) or 0) >= meta["max_concurrent_per_target"]:
            raise _Saturated

        cap = await session.scalar(
            select(ProbeCapability).where(
                ProbeCapability.tenant_id == tenant_id, ProbeCapability.incident_id == incident_id,
                ProbeCapability.catalog_id == catalog_id,
            ).with_for_update()
        )
        if cap is None:
            cap = ProbeCapability(
                id=uuid4(), tenant_id=tenant_id, incident_id=incident_id, catalog_id=catalog_id,
                catalog_version=OPS_CATALOG_VERSION, version=1,
                max_calls=max(meta["max_calls_per_incident"], probe_limit), used_calls=0,
                max_response_bytes=meta["max_response_bytes"], timeout_ms=meta["timeout_ms"],
                expires_at=observed + timedelta(seconds=300),
            )
            session.add(cap)
            await session.flush()

        max_bytes = min(meta["max_response_bytes"], cap.max_response_bytes)
        timeout_ms = min(meta["timeout_ms"], cap.timeout_ms)
        # The read collector has a 200 ms floor. Reject an unrepresentable
        # authority rather than silently exceed its deadline or excerpt budget.
        marker, _ = _build_excerpt(
            {"kind": OPS_KIND[catalog_id], "status": "DENIED_OVERSIZED"},
            catalog_id=catalog_id, target_id=cfg.target_id, revision=cfg.revision,
            observed=observed, collected=observed, max_bytes=MAX_OPS_EXCERPT_BYTES,
        )
        valid_cap = (cap.catalog_version == OPS_CATALOG_VERSION and cap.version >= 1
                     and cap.max_calls > 0 and 0 <= cap.used_calls <= cap.max_calls
                     and timeout_ms >= 200 and len(marker.encode("utf-8")) <= max_bytes)

        incident.probe_used += 1
        recent = int((await session.scalar(
            select(func.count(ProbeCall.id)).join(Incident, Incident.id == ProbeCall.incident_id).where(
                Incident.tenant_id == tenant_id, ProbeCall.catalog_id == catalog_id,
                ProbeCall.outcome.in_(("OK", "UNAVAILABLE", "RESERVED")),
                ProbeCall.created_at >= observed - timedelta(seconds=60),
            )
        )) or 0)
        if (
            not valid_cap or cap.revoked_at is not None or utc(cap.expires_at) <= observed or cap.used_calls >= cap.max_calls
            or recent >= meta["rate_limit_per_minute"]
        ):
            session.add(ProbeCall(id=uuid4(), incident_id=incident_id, step_no=step_no, catalog_id=catalog_id, outcome="DENIED"))
            return ProbeResult("DENIED", None, "")

        cap.used_calls += 1
        call_id = uuid4()
        session.add(ProbeCall(
            id=call_id, incident_id=incident_id, step_no=step_no, catalog_id=catalog_id,
            outcome="RESERVED", evidence_id=None, created_at=observed,
        ))
        return _Reservation(
            call_id, max_bytes, timeout_ms, step_no, _capability_binding(cap),
        )


async def _replay_recorded(
    session: AsyncSession, recorded: ProbeCall, incident: Incident, tenant_id: str, incident_id: UUID, catalog_id: str,
) -> ProbeResult:
    if recorded.catalog_id != catalog_id:
        raise ProbeDenied("probe identity changed for recorded step")
    if recorded.outcome == "DENIED" and recorded.evidence_id is None:
        return ProbeResult("DENIED", None, "")
    if recorded.outcome == "RESERVED" and recorded.evidence_id is None:
        # Not yet terminal: never repeat uncertain work; recovery terminalizes it explicitly.
        return ProbeResult("UNAVAILABLE", None, "")
    if recorded.outcome not in {"OK", "UNAVAILABLE"} or recorded.evidence_id is None:
        raise ProbeDenied("recorded operational probe result is inconsistent")
    ev = await session.get(Evidence, recorded.evidence_id)
    if (
        ev is None or ev.tenant_id != tenant_id or ev.incident_id != incident_id
        or ev.target_id != incident.target_id or ev.source != catalog_id
        or ev.source_version != OPS_SOURCE_VERSION or ev.classification != "INTERNAL"
        or (recorded.outcome == "OK") != (ev.validity == "VALID")
    ):
        raise ProbeDenied("recorded operational probe evidence failed integrity checks")
    if classify_evidence_freshness(ev) == "EXPIRED":
        raise ProbeDenied("recorded operational probe evidence expired")
    if hashlib.sha256(ev.redacted_excerpt.encode("utf-8")).hexdigest() != ev.sha256:
        raise ProbeDenied("recorded operational probe digest mismatch")
    return ProbeResult(recorded.outcome, ev.id, ev.redacted_excerpt)


async def _publish(
    sessions: async_sessionmaker[AsyncSession], tenant_id: str, incident_id: UUID, resv: _Reservation,
    catalog_id: str, cfg: OperationalTargetConfig, payload: dict[str, Any], validity: str,
    observed_ts: datetime, collected: datetime,
) -> ProbeResult:
    """Re-validate authority, then finalize the reservation exactly once."""
    pub_now = datetime.now(UTC)
    async with sessions() as session, session.begin():
        incident = await session.scalar(
            select(Incident).where(Incident.id == incident_id, Incident.tenant_id == tenant_id).with_for_update()
        )
        if incident is None or incident.target_id != cfg.target_id or cfg.tenant_id != tenant_id:
            raise ProbeDenied("operational reservation ownership mismatch")
        call_row = await session.scalar(select(ProbeCall).where(
            ProbeCall.id == resv.call_id, ProbeCall.incident_id == incident_id,
        ).with_for_update())
        if call_row is None:
            return ProbeResult("UNAVAILABLE", None, "")
        if call_row.step_no != resv.step_no or call_row.catalog_id != catalog_id:
            raise ProbeDenied("operational reservation identity mismatch")
        if call_row.outcome != "RESERVED":
            return await _replay_recorded(session, call_row, incident, tenant_id, incident_id, catalog_id)
        if call_row.evidence_id is not None:
            raise ProbeDenied("nonterminal operational reservation already has evidence")
        cap = await session.scalar(select(ProbeCapability).where(
            ProbeCapability.tenant_id == tenant_id, ProbeCapability.incident_id == incident_id,
            ProbeCapability.catalog_id == catalog_id,
        ).with_for_update())
        current = get_operational_target(tenant_id, cfg.target_id)
        why = None
        if incident.status_projection in BLOCKED_INCIDENT_STATES:
            why = "INCIDENT_CLOSED"
        elif (cap is None or cap.revoked_at is not None or utc(cap.expires_at) <= pub_now
              or resv.capability_binding != _capability_binding(cap)
              or not 1 <= cap.used_calls <= cap.max_calls):
            why = "AUTHORITY_REVOKED"
        elif current != cfg:
            why = "TARGET_CHANGED"
        if why is not None:
            payload, validity, observed_ts = _unavailable(catalog_id, why), "INVALID", collected
        excerpt, ok = _build_excerpt(
            payload, catalog_id=catalog_id, target_id=cfg.target_id, revision=cfg.revision,
            observed=observed_ts, collected=collected, max_bytes=resv.max_bytes,
        )
        if not ok:
            validity = "INVALID"
        evidence_id = uuid4()
        session.add(Evidence(
            id=evidence_id, tenant_id=tenant_id, incident_id=incident_id, target_id=cfg.target_id,
            source=catalog_id, source_version=OPS_SOURCE_VERSION, target_version=None,
            observed_at=observed_ts, expires_at=collected + timedelta(days=EVIDENCE_RETENTION_DAYS),
            sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
            redacted_excerpt=excerpt, classification="INTERNAL", validity=validity,
        ))
        await session.flush()
        call_row.outcome = "OK" if validity == "VALID" else "UNAVAILABLE"
        call_row.evidence_id = evidence_id
        return ProbeResult(call_row.outcome, evidence_id, excerpt)


async def invoke_operational_probe(
    sessions: async_sessionmaker[AsyncSession], tenant_id: str, incident_id: UUID, step_no: int,
    catalog_id: str, target_cfg: OperationalTargetConfig, *, now: datetime | None = None,
) -> ProbeResult:
    """Invoke one allowlisted read-only operational probe under full gateway governance."""
    if step_no < 1:
        raise ProbeDenied("step must be positive")
    if catalog_id not in OPERATIONAL_PROBES:
        raise ProbeDenied("operational probe catalog is not allowlisted")
    if target_cfg.tenant_id != tenant_id:
        raise ProbeDenied("operational target tenant mismatch")

    # Caller-supplied dataclasses and revision strings are not authority.
    # Bind collection to the independently returned registry snapshot; a
    # caller mutating its original object while the reservation awaits DB I/O
    # cannot change the authorized endpoints.
    registered = get_operational_target(tenant_id, target_cfg.target_id)
    if registered is None or registered != target_cfg:
        raise ProbeDenied("operational target registration changed")
    target_cfg = registered

    deadline = asyncio.get_running_loop().time() + RESERVATION_WAIT_SECONDS
    while True:
        collected = (now or datetime.now(UTC)).astimezone(UTC)
        try:
            reserved = await _reserve(sessions, tenant_id, incident_id, step_no, catalog_id, target_cfg, collected)
            break
        except _Saturated:
            if asyncio.get_running_loop().time() >= deadline:
                raise ProbeDenied("operational probe concurrency limit") from None
            await asyncio.sleep(0.05)
    if isinstance(reserved, ProbeResult):
        return reserved

    deadline_scope = asyncio.timeout(max(0.5, reserved.timeout_ms / 1000.0 + 0.5))
    try:
        async with deadline_scope:
            payload, validity, observed_ts = await _collect_operational_payload(
                sessions, catalog_id, target_cfg, collected, reserved.timeout_ms,
            )
    except asyncio.CancelledError:
        await asyncio.shield(_publish(
            sessions, tenant_id, incident_id, reserved, catalog_id, target_cfg,
            _unavailable(catalog_id, "CANCELLED"), "INVALID", collected, collected,
        ))
        raise
    except TimeoutError:
        # Distinguish a bounded collection deadline from an unexpected implementation failure.
        reason = "COLLECTION_TIMEOUT" if deadline_scope.expired() else "COLLECTION_FAILED"
        payload, validity, observed_ts = _unavailable(catalog_id, reason), "INVALID", collected
    except Exception:  # noqa: BLE001 - collection failure becomes an explicit UNAVAILABLE observation
        payload, validity, observed_ts = _unavailable(catalog_id, "COLLECTION_FAILED"), "INVALID", collected
    return await _publish(
        sessions, tenant_id, incident_id, reserved, catalog_id, target_cfg, payload, validity, observed_ts, collected,
    )


async def recover_abandoned_reservations(
    sessions: async_sessionmaker[AsyncSession], tenant_id: str, incident_id: UUID,
    *, now: datetime | None = None, wait: bool = True,
) -> int:
    """Terminalize RESERVED probes whose worker is gone, without repeating the observation.

    A reservation whose lease has not yet expired may still be running; with `wait` the call
    sleeps until the lease ends (bounded by the catalog timeout plus grace). The terminal record is
    an UNAVAILABLE observation with a deterministic id, so budget accounting is unchanged and the
    abandoned attempt can never count as corroborating evidence.
    """
    recovered = 0
    loop = asyncio.get_running_loop()
    # A lease's persisted wall clock is evidence, not permission to extend
    # this recovery call indefinitely after clock skew or corrupt timestamps.
    wait_deadline = loop.time() + max(
        meta["timeout_ms"] for meta in OPERATIONAL_PROBE_CATALOG.values()
    ) / 1000.0 + LEASE_GRACE_SECONDS + 0.5
    while True:
        ref = (now or datetime.now(UTC)).astimezone(UTC)
        async with sessions() as session:
            rows = list((await session.scalars(
                select(ProbeCall).join(Incident, Incident.id == ProbeCall.incident_id).where(
                    ProbeCall.incident_id == incident_id, Incident.tenant_id == tenant_id,
                    ProbeCall.outcome == "RESERVED",
                    ProbeCall.catalog_id.in_(sorted(OPERATIONAL_PROBES)),
                ).order_by(ProbeCall.step_no)
            )).all())
        if not rows:
            return recovered
        pending_wait = 0.0
        progressed = False
        for row in rows:
            if row.evidence_id is not None:
                # Publication links evidence and terminalizes a call atomically.
                # Preserve this impossible recorded state; never overwrite or
                # affirm its evidence to make recovery appear successful.
                raise ProbeDenied("nonterminal operational reservation already has evidence")
            lease = OPERATIONAL_PROBE_CATALOG[row.catalog_id]["timeout_ms"] / 1000.0
            remaining = lease + LEASE_GRACE_SECONDS + 0.5 - (ref - utc(row.created_at)).total_seconds()
            if remaining > 0:
                pending_wait = max(pending_wait, remaining)
                continue
            if await _terminalize_abandoned(sessions, tenant_id, incident_id, row.id, now=ref):
                recovered += 1
                progressed = True
        remaining_wait = wait_deadline - loop.time()
        if pending_wait <= 0:
            # A concurrent terminalization/deletion can leave no work to do.
            # Avoid cycling forever on the identical unprogressable roster.
            if not progressed or remaining_wait <= 0:
                return recovered
            continue
        if not wait or now is not None or remaining_wait <= 0:
            return recovered
        await asyncio.sleep(min(pending_wait, 1.0, remaining_wait))


async def _terminalize_abandoned(
    sessions: async_sessionmaker[AsyncSession], tenant_id: str, incident_id: UUID, call_id: UUID,
    *, now: datetime | None = None,
) -> bool:
    async with sessions() as session, session.begin():
        incident = await session.scalar(
            select(Incident).where(Incident.id == incident_id, Incident.tenant_id == tenant_id).with_for_update()
        )
        if incident is None:
            return False
        row = await session.scalar(select(ProbeCall).where(
            ProbeCall.id == call_id, ProbeCall.incident_id == incident_id,
        ).with_for_update())
        if row is None or row.outcome != "RESERVED" or row.catalog_id not in OPERATIONAL_PROBES:
            return False
        if row.evidence_id is not None:
            # Repeat the check on the locked row, not just the pre-read.
            raise ProbeDenied("nonterminal operational reservation already has evidence")
        stamp = utc(row.created_at)
        ref = (now or datetime.now(UTC)).astimezone(UTC)
        lease = OPERATIONAL_PROBE_CATALOG[row.catalog_id]["timeout_ms"] / 1000.0
        # A pre-lock snapshot is not proof of abandonment. Recheck the same
        # catalog lease against the locked persisted clock before writing.
        if (ref - stamp).total_seconds() < lease + LEASE_GRACE_SECONDS + 0.5:
            return False
        excerpt, _ = _build_excerpt(
            _unavailable(row.catalog_id, "ABANDONED"), catalog_id=row.catalog_id, target_id=incident.target_id,
            revision="abandoned", observed=stamp, collected=stamp, max_bytes=MAX_OPS_EXCERPT_BYTES,
        )
        evidence_id = uuid5(call_id, "abandoned-reservation")
        session.add(Evidence(
            id=evidence_id, tenant_id=tenant_id, incident_id=incident_id, target_id=incident.target_id,
            source=row.catalog_id, source_version=OPS_SOURCE_VERSION, target_version=None,
            observed_at=stamp, expires_at=stamp + timedelta(days=EVIDENCE_RETENTION_DAYS),
            sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest(), redacted_excerpt=excerpt,
            classification="INTERNAL", validity="INVALID",
        ))
        await session.flush()
        row.outcome, row.evidence_id = "UNAVAILABLE", evidence_id
        return True
