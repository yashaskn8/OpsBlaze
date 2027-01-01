import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from opentelemetry.context import Context
from sqlalchemy import case, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.events import UI_EVENT_NOTIFY_CHANNEL, notify_ui_event
from backend.lifecycle import ACTIVE_STATES
from backend.models import (
    AdmissionUsage,
    Incident,
    OutboxEntry,
    PolicyAssignment,
    UIEvent,
)
from backend.policy.constants import INCUMBENT_POLICY_ID
from backend.schemas import IncidentCreate
from backend.settings import Settings, get_settings
from backend.telemetry import record_incident_admitted, trace_operation
from backend.trace_identity import recorded_span_ids
from backend.trace_refs import store_trace_ref


class IdempotencyConflict(Exception):
    pass


class RateLimited(Exception):
    pass


def request_fingerprint(payload: IncidentCreate) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_PG_ADMIT_CHECK_AND_INCIDENT_SQL = text("""
WITH existing AS (
    SELECT id, request_sha256
    FROM incident
    WHERE tenant_id = :tenant_id AND client_key = :client_key
    LIMIT 1
),
counts AS (
    SELECT
        count(*) AS global_count,
        count(CASE WHEN tenant_id = :tenant_id THEN 1 END) AS tenant_count
    FROM incident
    WHERE status_projection IN (
        'DISPATCH_PENDING', 'INVESTIGATING', 'AWAITING_APPROVAL',
        'CANCEL_REQUESTED', 'REVIEW_ACKNOWLEDGED'
    )
),
gate AS (
    SELECT
        c.global_count,
        c.tenant_count,
        (SELECT count(*) FROM existing) AS has_existing
    FROM counts c
),
slot AS (
    INSERT INTO admission_usage (tenant_id, window_start, accepted)
    SELECT :tenant_id, :window_start, 1
    FROM gate
    WHERE has_existing = 0 AND global_count < :global_limit AND tenant_count < :tenant_limit
    ON CONFLICT (tenant_id, window_start) DO UPDATE
        SET accepted = admission_usage.accepted + 1
        WHERE admission_usage.accepted < :limit
    RETURNING 1
),
ins_inc AS (
    INSERT INTO incident (
        id, tenant_id, client_key, request_sha256, target_id,
        created_by, status_projection, status_version, probe_used
    )
    SELECT
        :id, :tenant_id, :client_key, :request_sha256, :target_id,
        :created_by, 'DISPATCH_PENDING', 1, 0
    FROM slot
    RETURNING
        id, tenant_id, client_key, request_sha256, target_id, created_by,
        status_projection, status_version, created_at, probe_used,
        projector_lock_marker, phase_entered_at, operator_handoff_reason
)
SELECT
    CASE
        WHEN EXISTS (SELECT 1 FROM ins_inc) THEN 'ADMITTED'
        WHEN (SELECT has_existing FROM gate) > 0 THEN 'EXISTING'
        WHEN (SELECT global_count FROM gate) >= :global_limit THEN 'GLOBAL_FULL'
        WHEN (SELECT tenant_count FROM gate) >= :tenant_limit THEN 'TENANT_FULL'
        ELSE 'RATE_LIMITED'
    END AS outcome,
    (SELECT id FROM existing) AS existing_id,
    i.*
FROM (SELECT 1) AS _one
LEFT JOIN ins_inc i ON true
""")

_PG_ADMIT_CHILDREN_SQL = text("""
WITH ins_pa AS (
    INSERT INTO policy_assignment (tenant_id, incident_id, policy_id, bundle_id, rollout_id, source)
    VALUES (:tenant_id, :incident_id, :policy_id, NULL, NULL, 'PINNED_INCUMBENT')
    RETURNING 1
),
ins_ob AS (
    INSERT INTO outbox (incident_id, kind)
    VALUES (:incident_id, 'START_WORKFLOW')
    RETURNING 1
),
ins_ui AS (
    INSERT INTO ui_event (tenant_id, incident_id, kind, projection_version)
    VALUES (:tenant_id, :incident_id, 'ADMITTED', 1)
    RETURNING 1
),
ntf AS (
    SELECT pg_notify(:channel, :payload)
)
SELECT
    (SELECT count(*) FROM ins_pa),
    (SELECT count(*) FROM ins_ob),
    (SELECT count(*) FROM ins_ui),
    (SELECT 1 FROM ntf)
""")


async def admit_incident(
    session: AsyncSession, tenant_id: str, client_key: str, payload: IncidentCreate,
    created_by: str | None = None,
    *, settings: Settings | None = None,
    stage_admission: Callable[[Incident], None] | None = None,
) -> Incident:
    """Atomically persist the incident and a pending workflow-start intent."""
    settings = get_settings() if settings is None else settings
    fingerprint = request_fingerprint(payload)
    incident = Incident(
        id=uuid4(),
        tenant_id=tenant_id,
        client_key=client_key,
        request_sha256=fingerprint,
        target_id=payload.target_id,
        created_by=created_by,
        status_projection="DISPATCH_PENDING",
        status_version=1,
    )
    try:
        with trace_operation("opsblaze.incident.admit", incident_id=incident.id, parent=Context()) as span:
            async with session.begin():
                is_pg = session.bind.dialect.name == "postgresql"
                tenant_limit = settings.max_active_incidents_per_tenant
                global_limit = settings.max_active_incidents_global
                if tenant_limit < 1 or global_limit < 1:
                    raise ValueError("active incident limits must be positive")
                if is_pg and stage_admission is None:
                    limit = settings.admission_limit_per_minute
                    if limit < 1:
                        raise ValueError("admission limit must be positive")
                    # Fast lock-free idempotency replay check before contending on global lock.
                    replay = await session.scalar(
                        select(Incident).where(
                            Incident.tenant_id == tenant_id,
                            Incident.client_key == client_key,
                        )
                    )
                    if replay is not None:
                        if replay.request_sha256 != fingerprint:
                            record_incident_admitted("conflict")
                            raise IdempotencyConflict("idempotency key reused for different payload")
                        record_incident_admitted("idempotent_replay")
                        return replay
                    # Serialize global admission-capacity reads across PostgreSQL processes,
                    # then fuse existing+counts+quota+insert into ONE statement to minimize lock hold.
                    await session.execute(text("SELECT pg_advisory_xact_lock(817263)"))
                    now_win = datetime.now(UTC).replace(second=0, microsecond=0)
                    row = (
                        await session.execute(
                            _PG_ADMIT_CHECK_AND_INCIDENT_SQL,
                            {
                                "id": incident.id,
                                "tenant_id": tenant_id,
                                "client_key": client_key,
                                "request_sha256": fingerprint,
                                "target_id": payload.target_id,
                                "created_by": created_by,
                                "window_start": now_win,
                                "limit": limit,
                                "global_limit": global_limit,
                                "tenant_limit": tenant_limit,
                            },
                        )
                    ).mappings().one()
                    outcome = row["outcome"]
                    if outcome == "EXISTING":
                        existing = await session.get(Incident, row["existing_id"])
                        if existing.request_sha256 != fingerprint:
                            record_incident_admitted("conflict")
                            raise IdempotencyConflict("idempotency key reused for different payload")
                        record_incident_admitted("idempotent_replay")
                        return existing
                    if outcome == "GLOBAL_FULL":
                        record_incident_admitted("rate_limited")
                        raise RateLimited("global active-incident capacity exhausted")
                    if outcome == "TENANT_FULL":
                        record_incident_admitted("rate_limited")
                        raise RateLimited("tenant active-incident capacity exhausted")
                    if outcome != "ADMITTED":
                        record_incident_admitted("rate_limited")
                        raise RateLimited("tenant admission limit reached")
                    await session.execute(
                        _PG_ADMIT_CHILDREN_SQL,
                        {
                            "tenant_id": tenant_id,
                            "incident_id": incident.id,
                            "policy_id": INCUMBENT_POLICY_ID,
                            "channel": UI_EVENT_NOTIFY_CHANNEL,
                            "payload": f"{tenant_id}:{incident.id}",
                        },
                    )
                    span_ids = recorded_span_ids(span)
                    if span_ids is not None:
                        await store_trace_ref(session, tenant_id, incident.id, "incident", incident.id, span_ids)
                    inc_cols = {k: v for k, v in row.items() if k not in ("outcome", "existing_id")}
                    incident = Incident(**inc_cols)
                else:
                    if is_pg:
                        await session.execute(text("SELECT pg_advisory_xact_lock(817263)"))
                    existing_sq = (
                        select(Incident.id)
                        .where(
                            Incident.tenant_id == tenant_id,
                            Incident.client_key == client_key,
                        )
                        .limit(1)
                        .scalar_subquery()
                    )
                    existing_id, global_count, tenant_count = (
                        await session.execute(
                            select(
                                existing_sq,
                                func.count(),
                                func.count(case((Incident.tenant_id == tenant_id, 1))),
                            )
                            .select_from(Incident)
                            .where(Incident.status_projection.in_(ACTIVE_STATES))
                        )
                    ).one()
                    if existing_id is not None:
                        existing = await session.get(Incident, existing_id)
                        if existing.request_sha256 != fingerprint:
                            record_incident_admitted("conflict")
                            raise IdempotencyConflict("idempotency key reused for different payload")
                        record_incident_admitted("idempotent_replay")
                        return existing
                    if (global_count or 0) >= global_limit:
                        record_incident_admitted("rate_limited")
                        raise RateLimited("global active-incident capacity exhausted")
                    if (tenant_count or 0) >= tenant_limit:
                        record_incident_admitted("rate_limited")
                        raise RateLimited("tenant active-incident capacity exhausted")
                    await reserve_admission_slot(
                        session, tenant_id, limit=settings.admission_limit_per_minute,
                    )
                    session.add(incident)
                    session.add(
                        PolicyAssignment(
                            tenant_id=tenant_id,
                            incident_id=incident.id,
                            policy_id=INCUMBENT_POLICY_ID,
                            bundle_id=None,
                            rollout_id=None,
                            source="PINNED_INCUMBENT",
                        )
                    )
                    session.add(OutboxEntry(incident_id=incident.id, kind="START_WORKFLOW"))
                    if stage_admission is not None:
                        await session.flush()
                        stage_admission(incident)
                    session.add(UIEvent(tenant_id=tenant_id, incident_id=incident.id, kind="ADMITTED", projection_version=1))
                    await notify_ui_event(session, tenant_id, incident.id)
                    span_ids = recorded_span_ids(span)
                    if span_ids is not None:
                        await session.flush()
                        await store_trace_ref(session, tenant_id, incident.id, "incident", incident.id, span_ids)
        record_incident_admitted("admitted")
        return incident
    except IntegrityError:
        await session.rollback()
        existing = await session.scalar(
            select(Incident).where(
                Incident.tenant_id == tenant_id, Incident.client_key == client_key
            )
        )
        if existing is None:
            raise
        if existing.request_sha256 != fingerprint:
            record_incident_admitted("conflict")
            raise IdempotencyConflict("idempotency key reused for different payload") from None
        record_incident_admitted("idempotent_replay")
        return existing


async def find_incident(
    session: AsyncSession, tenant_id: str, incident_id: UUID
) -> Incident | None:
    return await session.scalar(
        select(Incident).where(
            Incident.tenant_id == tenant_id, Incident.id == incident_id
        )
    )

class VersionConflict(Exception):
    pass


async def request_cancellation(
    session: AsyncSession, tenant_id: str, incident_id: UUID, expected_version: int
) -> Incident | None:
    async with session.begin():
        incident = await session.scalar(
            select(Incident)
            .where(Incident.id == incident_id, Incident.tenant_id == tenant_id)
            .with_for_update()
        )
        if incident is None:
            return None
        if incident.status_version != expected_version:
            raise VersionConflict("incident version changed; refetch before retrying")
        if incident.status_projection not in {
            "DISPATCH_PENDING", "INVESTIGATING", "AWAITING_APPROVAL",
        }:
            raise VersionConflict("incident is past the cancellable checkpoint")
        incident.status_projection = "CANCEL_REQUESTED"
        incident.phase_entered_at = datetime.now(UTC)
        incident.status_version += 1
        session.add(OutboxEntry(incident_id=incident.id, kind="CANCEL_WORKFLOW"))
        session.add(UIEvent(tenant_id=tenant_id, incident_id=incident.id, kind="CANCEL_REQUESTED", projection_version=incident.status_version))
        await notify_ui_event(session, tenant_id, incident.id)
    return incident

async def acknowledge_review(
    session: AsyncSession, tenant_id: str, incident_id: UUID, expected_version: int
) -> Incident | None:
    """Durably record an operator acknowledgement before signaling Temporal."""
    async with session.begin():
        incident = await session.scalar(
            select(Incident)
            .where(Incident.id == incident_id, Incident.tenant_id == tenant_id)
            .with_for_update()
        )
        if incident is None:
            return None
        if incident.status_version != expected_version:
            raise VersionConflict("incident version changed; refetch before retrying")
        if incident.status_projection != "AWAITING_APPROVAL":
            raise VersionConflict("incident is not awaiting review")
        incident.status_projection = "REVIEW_ACKNOWLEDGED"
        incident.phase_entered_at = datetime.now(UTC)
        incident.status_version += 1
        session.add(OutboxEntry(incident_id=incident.id, kind="ACKNOWLEDGE_REVIEW"))
        session.add(UIEvent(tenant_id=tenant_id, incident_id=incident.id, kind="REVIEW_ACKNOWLEDGED", projection_version=incident.status_version))
        await notify_ui_event(session, tenant_id, incident.id)
    return incident


async def reserve_admission_slot(
    session: AsyncSession,
    tenant_id: str,
    limit: int | None = None,
) -> None:
    """Atomic per-tenant fixed-window counter in the incident transaction."""
    if limit is None:
        limit = get_settings().admission_limit_per_minute
    if limit < 1:
        raise ValueError("admission limit must be positive")

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    if session.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif session.bind.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError("unsupported admission database dialect")

    stmt = (
        insert(AdmissionUsage)
        .values(tenant_id=tenant_id, window_start=now, accepted=1)
        .on_conflict_do_update(
            index_elements=["tenant_id", "window_start"],
            set_={"accepted": AdmissionUsage.accepted + 1},
            where=AdmissionUsage.accepted < limit,
        )
        .returning(AdmissionUsage.accepted)
    )
    if (await session.scalar(stmt)) is None:
        raise RateLimited("tenant admission limit reached")


async def enforce_active_capacity(
    session: AsyncSession,
    tenant_id: str,
    *, settings: Settings | None = None,
) -> None:
    """Recount durable active work; a crash cannot strand capacity counters."""
    settings = get_settings() if settings is None else settings
    tenant_limit = settings.max_active_incidents_per_tenant
    global_limit = settings.max_active_incidents_global
    if tenant_limit < 1 or global_limit < 1:
        raise ValueError("active incident limits must be positive")
    global_count, tenant_count = (
        await session.execute(
            select(
                func.count(),
                func.count(case((Incident.tenant_id == tenant_id, 1))),
            )
            .select_from(Incident)
            .where(Incident.status_projection.in_(ACTIVE_STATES))
        )
    ).one()
    if (global_count or 0) >= global_limit:
        raise RateLimited("global active-incident capacity exhausted")
    if (tenant_count or 0) >= tenant_limit:
        raise RateLimited("tenant active-incident capacity exhausted")
