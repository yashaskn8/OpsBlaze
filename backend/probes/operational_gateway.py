"""Governed read-only operational probes enforcing gateway budgets, capabilities, and provenance.

All I/O executes strictly outside database write transactions:
1. Short DB transaction validates tenant/incident/step/budget/capability/rate and commits RESERVED ProbeCall.
2. Bounded read-only loopback HTTP / PostgreSQL observation executes without holding a DB write lock.
3. Short DB transaction redacts payload, computes SHA-256, persists Evidence, and finalizes ProbeCall.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.adapters.simulator import utc
from backend.models import Evidence, Incident, ProbeCall, ProbeCapability
from backend.probes.gateway import (
    EVIDENCE_RETENTION_DAYS,
    ProbeDenied,
    ProbeResult,
    _lock_native_probe_budget,
    classify_evidence_freshness,
    redact_evidence_excerpt,
)
from backend.probes.operational_targets import OperationalTargetConfig
from backend.probes.read_only_collectors import (
    collect_change_evidence,
    collect_dependency_evidence,
    collect_http_health,
    collect_log_evidence,
    collect_postgres_observation,
    collect_resource_queue_evidence,
)
from backend.settings import get_settings

OPS_CATALOG_VERSION = "ops-catalog-v1"
OPS_SOURCE_VERSION = "ops-collector-v1"
MAX_OPS_EXCERPT_BYTES = 512

OPERATIONAL_PROBE_CATALOG: dict[str, dict[str, Any]] = {
    "ops.health": {
        "catalog_id": "ops.health",
        "catalog_version": OPS_CATALOG_VERSION,
        "read_only": True,
        "max_calls_per_incident": 2,
        "timeout_ms": 2000,
        "max_response_bytes": MAX_OPS_EXCERPT_BYTES,
        "max_concurrent_per_target": 4,
        "rate_limit_per_minute": 60,
        "cost_units": 1,
    },
    "ops.dependencies": {
        "catalog_id": "ops.dependencies",
        "catalog_version": OPS_CATALOG_VERSION,
        "read_only": True,
        "max_calls_per_incident": 2,
        "timeout_ms": 1000,
        "max_response_bytes": MAX_OPS_EXCERPT_BYTES,
        "max_concurrent_per_target": 4,
        "rate_limit_per_minute": 60,
        "cost_units": 1,
    },
    "ops.config": {
        "catalog_id": "ops.config",
        "catalog_version": OPS_CATALOG_VERSION,
        "read_only": True,
        "max_calls_per_incident": 2,
        "timeout_ms": 2000,
        "max_response_bytes": MAX_OPS_EXCERPT_BYTES,
        "max_concurrent_per_target": 4,
        "rate_limit_per_minute": 60,
        "cost_units": 1,
    },
    "ops.resources": {
        "catalog_id": "ops.resources",
        "catalog_version": OPS_CATALOG_VERSION,
        "read_only": True,
        "max_calls_per_incident": 2,
        "timeout_ms": 2000,
        "max_response_bytes": MAX_OPS_EXCERPT_BYTES,
        "max_concurrent_per_target": 4,
        "rate_limit_per_minute": 60,
        "cost_units": 2,
    },
    "ops.logs": {
        "catalog_id": "ops.logs",
        "catalog_version": OPS_CATALOG_VERSION,
        "read_only": True,
        "max_calls_per_incident": 2,
        "timeout_ms": 2000,
        "max_response_bytes": MAX_OPS_EXCERPT_BYTES,
        "max_concurrent_per_target": 4,
        "rate_limit_per_minute": 60,
        "cost_units": 2,
    },
    "ops.postgres": {
        "catalog_id": "ops.postgres",
        "catalog_version": OPS_CATALOG_VERSION,
        "read_only": True,
        "max_calls_per_incident": 2,
        "timeout_ms": 2000,
        "max_response_bytes": MAX_OPS_EXCERPT_BYTES,
        "max_concurrent_per_target": 4,
        "rate_limit_per_minute": 60,
        "cost_units": 3,
    },
}

OPERATIONAL_PROBES: frozenset[str] = frozenset(OPERATIONAL_PROBE_CATALOG)


async def _fetch_json_bounded(url: str, *, timeout_s: float = 2.0) -> dict[str, Any] | None:
    try:
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=timeout_s) as client:
            resp = await client.get(url)
        if resp.status_code != 200:
            return None
        parsed = json.loads(resp.content[:4096].decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


async def _collect_operational_payload(
    sessions: async_sessionmaker[AsyncSession],
    catalog_id: str,
    target_cfg: OperationalTargetConfig,
    observed: datetime,
    timeout_ms: int,
) -> tuple[dict[str, Any], str, datetime]:
    """Execute one bounded read-only collector outside write transactions.

    Returns (compact_payload, validity, observation_timestamp).
    """
    timeout_s = max(0.2, min(5.0, timeout_ms / 1000.0))
    if catalog_id == "ops.health":
        services_out: dict[str, dict[str, Any]] = {}
        effective_obs = observed
        for svc, url in sorted(target_cfg.health_endpoints.items()):
            rec = await collect_http_health(svc, url, timeout_seconds=timeout_s, now=observed)
            body = rec.payload.get("body_fields") or {}
            services_out[svc] = {
                "ok": bool(rec.payload.get("healthy")),
                "code": rec.payload.get("status_code"),
                "err": rec.payload.get("transport_error"),
                "db": body.get("database"),
                "dep": body.get("dependency"),
                "e": body.get("error"),
            }
            if rec.observed_at < effective_obs:
                effective_obs = rec.observed_at
        return {"kind": "service_health", "services": services_out}, "VALID", effective_obs

    if catalog_id == "ops.dependencies":
        rec = collect_dependency_evidence(
            target_cfg.target_id, [[a, b] for a, b in target_cfg.dependencies], observed_at=observed,
        )
        return {"kind": "service_dependencies", "edges": rec.payload["edges"]}, "VALID", observed

    if catalog_id == "ops.postgres":
        if not target_cfg.postgres_service:
            return {"kind": "postgresql_observation", "status": "UNAVAILABLE"}, "INVALID", observed
        async with sessions() as read_session:
            rec = await collect_postgres_observation(read_session, target_cfg.postgres_service, now=observed)
        if rec.availability != "OBSERVED":
            return {"kind": "postgresql_observation", "service": target_cfg.postgres_service, "status": "UNAVAILABLE"}, "INVALID", observed
        p = rec.payload
        return (
            {
                "kind": "postgresql_observation",
                "service": target_cfg.postgres_service,
                "ok": not bool(p.get("contended")),
                "lock_wait": int(p.get("lock_waiting_queries", 0)),
                "ungranted": int(p.get("ungranted_locks", 0)),
                "max_wait_s": float(p.get("max_lock_wait_seconds", 0.0)),
                "util": float(p.get("connection_utilization", 0.0)),
            },
            "VALID",
            observed,
        )

    if catalog_id == "ops.config":
        if not target_cfg.config_endpoint:
            return {"kind": "deployment_config_change", "status": "UNAVAILABLE"}, "INVALID", observed
        data = await _fetch_json_bounded(target_cfg.config_endpoint, timeout_s=timeout_s)
        if data is None:
            return {"kind": "deployment_config_change", "status": "UNAVAILABLE"}, "INVALID", observed
        svc = str(data.get("service") or target_cfg.target_id)[:64]
        rec = collect_change_evidence(
            svc,
            change_detected=bool(data.get("change_detected", False)),
            change_type=str(data.get("change_type", "config"))[:24],
            from_version=str(data.get("pinned_version", ""))[:32] or None,
            to_version=str(data.get("current_version", ""))[:32] or None,
            config_mismatch=bool(data.get("config_mismatch", False)),
            observed_at=observed,
        )
        return (
            {
                "kind": "deployment_config_change",
                "service": svc,
                "changed": bool(rec.payload["change_detected"]),
                "mismatch": bool(rec.payload["config_mismatch"]),
                "from": rec.payload["from_version"],
                "to": rec.payload["to_version"],
            },
            "VALID",
            observed,
        )

    if catalog_id == "ops.resources":
        if not target_cfg.resources_endpoint:
            return {"kind": "resource_queue_metrics", "status": "UNAVAILABLE"}, "INVALID", observed
        data = await _fetch_json_bounded(target_cfg.resources_endpoint, timeout_s=timeout_s)
        if data is None:
            return {"kind": "resource_queue_metrics", "status": "UNAVAILABLE"}, "INVALID", observed
        svc = str(data.get("service") or target_cfg.target_id)[:64]
        rec = collect_resource_queue_evidence(
            svc,
            cpu_utilization=float(data.get("cpu_utilization", 0.0)),
            memory_utilization=float(data.get("memory_utilization", 0.0)),
            pool_utilization=float(data.get("pool_utilization", 0.0)),
            queue_depth=int(data.get("queue_depth", 0)),
            queue_wait_ms=float(data.get("queue_wait_ms", 0.0)),
            observed_at=observed,
        )
        return (
            {
                "kind": "resource_queue_metrics",
                "service": svc,
                "sat": bool(rec.payload["saturated"]),
                "pool": rec.payload["pool_utilization"],
                "qdepth": rec.payload["queue_depth"],
                "qwait_ms": rec.payload["queue_wait_ms"],
            },
            "VALID",
            observed,
        )

    if catalog_id == "ops.logs":
        if not target_cfg.logs_endpoint:
            return {"kind": "application_logs", "status": "UNAVAILABLE"}, "INVALID", observed
        data = await _fetch_json_bounded(target_cfg.logs_endpoint, timeout_s=timeout_s)
        if data is None:
            return {"kind": "application_logs", "status": "UNAVAILABLE"}, "INVALID", observed
        svc = str(data.get("service") or target_cfg.target_id)[:64]
        entries = data.get("entries") if isinstance(data.get("entries"), list) else []
        rec = collect_log_evidence(svc, entries, observed_at=observed)
        return (
            {
                "kind": "application_logs",
                "service": svc,
                "total": rec.payload["total_lines"],
                "errors": rec.payload["error_count"],
                "ratio": rec.payload["error_ratio"],
                "cats": rec.payload["error_categories"],
            },
            "VALID",
            observed,
        )

    raise ProbeDenied("unsupported operational probe catalog")


async def invoke_operational_probe(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    incident_id: UUID,
    step_no: int,
    catalog_id: str,
    target_cfg: OperationalTargetConfig,
    *,
    now: datetime | None = None,
) -> ProbeResult:
    """Invoke one allowlisted read-only operational probe under full gateway governance."""
    if step_no < 1:
        raise ProbeDenied("step must be positive")
    if catalog_id not in OPERATIONAL_PROBES:
        raise ProbeDenied("operational probe catalog is not allowlisted")
    if target_cfg.tenant_id != tenant_id:
        raise ProbeDenied("operational target tenant mismatch")

    meta = OPERATIONAL_PROBE_CATALOG[catalog_id]
    probe_limit = get_settings().max_probe_calls_per_incident
    observed = (now or datetime.now(UTC)).astimezone(UTC)

    # Phase 1: Atomic DB reservation / idempotent replay check (no external I/O inside transaction).
    call_id: UUID | None = None
    max_bytes = meta["max_response_bytes"]
    timeout_ms = meta["timeout_ms"]
    async with sessions() as session:
        async with session.begin():
            incident = await session.scalar(
                select(Incident)
                .where(Incident.id == incident_id, Incident.tenant_id == tenant_id)
                .with_for_update()
            )
            if incident is None or incident.target_id != target_cfg.target_id:
                raise ProbeDenied("incident not found in tenant or target mismatch")
            recorded = await session.scalar(
                select(ProbeCall).where(
                    ProbeCall.incident_id == incident_id, ProbeCall.step_no == step_no,
                )
            )
            if recorded is not None:
                if recorded.catalog_id != catalog_id:
                    raise ProbeDenied("probe identity changed for recorded step")
                if recorded.outcome == "DENIED" and recorded.evidence_id is None:
                    return ProbeResult("DENIED", None, "")
                if recorded.outcome == "RESERVED" and recorded.evidence_id is None:
                    # Previous worker crashed after reserving budget before persisting evidence.
                    return ProbeResult("UNAVAILABLE", None, "")
                if recorded.outcome not in {"OK", "UNAVAILABLE"} or recorded.evidence_id is None:
                    raise ProbeDenied("recorded operational probe result is inconsistent")
                ev = await session.get(Evidence, recorded.evidence_id)
                if (
                    ev is None
                    or ev.tenant_id != tenant_id
                    or ev.incident_id != incident_id
                    or ev.target_id != incident.target_id
                    or ev.source != catalog_id
                    or ev.source_version != OPS_SOURCE_VERSION
                    or ev.classification != "INTERNAL"
                ):
                    raise ProbeDenied("recorded operational probe evidence failed integrity checks")
                if classify_evidence_freshness(ev) == "EXPIRED":
                    raise ProbeDenied("recorded operational probe evidence expired")
                if hashlib.sha256(ev.redacted_excerpt.encode("utf-8")).hexdigest() != ev.sha256:
                    raise ProbeDenied("recorded operational probe digest mismatch")
                return ProbeResult(recorded.outcome, ev.id, ev.redacted_excerpt)

            if step_no != incident.probe_used + 1:
                raise ProbeDenied("new probes must use the next sequential step")
            if incident.probe_used >= probe_limit:
                raise ProbeDenied("durable probe budget exhausted")

            if session.get_bind().dialect.name == "postgresql":
                await _lock_native_probe_budget(
                    session, tenant_id, incident.target_id, catalog_id, meta["max_concurrent_per_target"],
                )

            cap = await session.scalar(
                select(ProbeCapability).where(
                    ProbeCapability.tenant_id == tenant_id,
                    ProbeCapability.incident_id == incident_id,
                    ProbeCapability.catalog_id == catalog_id,
                ).with_for_update()
            )
            if cap is None:
                cap = ProbeCapability(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    incident_id=incident_id,
                    catalog_id=catalog_id,
                    catalog_version=OPS_CATALOG_VERSION,
                    version=1,
                    max_calls=max(meta["max_calls_per_incident"], probe_limit),
                    used_calls=0,
                    max_response_bytes=meta["max_response_bytes"],
                    timeout_ms=meta["timeout_ms"],
                    expires_at=observed + timedelta(seconds=300),
                )
                session.add(cap)
                await session.flush()

            incident.probe_used += 1
            if (
                cap.revoked_at is not None
                or utc(cap.expires_at) <= observed
                or cap.used_calls >= cap.max_calls
            ):
                session.add(
                    ProbeCall(
                        id=uuid4(), incident_id=incident_id, step_no=step_no,
                        catalog_id=catalog_id, outcome="DENIED",
                    )
                )
                return ProbeResult("DENIED", None, "")

            minute_ago = observed - timedelta(seconds=60)
            recent_calls = int((await session.scalar(
                select(func.count(ProbeCall.id))
                .join(Incident, Incident.id == ProbeCall.incident_id)
                .where(
                    Incident.tenant_id == tenant_id,
                    ProbeCall.catalog_id == catalog_id,
                    ProbeCall.outcome.in_(("OK", "UNAVAILABLE", "RESERVED")),
                    ProbeCall.created_at >= minute_ago,
                )
            )) or 0)
            if recent_calls >= meta["rate_limit_per_minute"]:
                session.add(
                    ProbeCall(
                        id=uuid4(), incident_id=incident_id, step_no=step_no,
                        catalog_id=catalog_id, outcome="DENIED",
                    )
                )
                return ProbeResult("DENIED", None, "")

            cap.used_calls += 1
            max_bytes = min(MAX_OPS_EXCERPT_BYTES, cap.max_response_bytes)
            timeout_ms = min(meta["timeout_ms"], cap.timeout_ms)
            call_id = uuid4()
            session.add(
                ProbeCall(
                    id=call_id,
                    incident_id=incident_id,
                    step_no=step_no,
                    catalog_id=catalog_id,
                    outcome="RESERVED",
                    evidence_id=None,
                    created_at=observed,
                )
            )

    # Phase 2: Bounded read-only observation outside any database write transaction.
    try:
        async with asyncio.timeout(max(0.5, timeout_ms / 1000.0 + 0.5)):
            payload_obj, validity, obs_ts = await _collect_operational_payload(
                sessions, catalog_id, target_cfg, observed, timeout_ms,
            )
    except Exception:  # noqa: BLE001
        payload_obj, validity, obs_ts = {"kind": catalog_id, "status": "UNAVAILABLE"}, "INVALID", observed

    raw_excerpt = json.dumps(payload_obj, sort_keys=True, separators=(",", ":"))
    if len(raw_excerpt.encode("utf-8")) > max_bytes:
        # Compact oversized summary fail-closed without leaking raw fields.
        raw_excerpt = json.dumps({"kind": payload_obj.get("kind", catalog_id), "status": "TRUNCATED_UNAVAILABLE"}, sort_keys=True, separators=(",", ":"))
        validity = "INVALID"
    try:
        excerpt, _ = redact_evidence_excerpt(raw_excerpt, max_bytes=max_bytes)
    except ProbeDenied:
        excerpt = json.dumps({"kind": catalog_id, "status": "DENIED_OVERSIZED"}, sort_keys=True, separators=(",", ":"))
        validity = "INVALID"

    digest = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
    outcome = "OK" if validity == "VALID" else "UNAVAILABLE"
    evidence_id = uuid4()

    # Phase 3: Short commit persisting redacted SHA-256 Evidence and finalizing ProbeCall.
    async with sessions() as session:
        async with session.begin():
            session.add(
                Evidence(
                    id=evidence_id,
                    tenant_id=tenant_id,
                    incident_id=incident_id,
                    target_id=target_cfg.target_id,
                    source=catalog_id,
                    source_version=OPS_SOURCE_VERSION,
                    target_version=None,
                    observed_at=obs_ts,
                    expires_at=observed + timedelta(days=EVIDENCE_RETENTION_DAYS),
                    sha256=digest,
                    redacted_excerpt=excerpt,
                    classification="INTERNAL",
                    validity=validity,
                )
            )
            call_row = await session.get(ProbeCall, call_id, with_for_update=True)
            if call_row is not None and call_row.outcome == "RESERVED":
                call_row.outcome = outcome
                call_row.evidence_id = evidence_id
    return ProbeResult(outcome, evidence_id, excerpt)
