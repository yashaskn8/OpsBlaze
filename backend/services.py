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


_ADMISSION_SHARD_COUNT = 8
_ACTIVE_STATES_SQL = (
    "'DISPATCH_PENDING', 'INVESTIGATING', 'AWAITING_APPROVAL', "
    "'CANCEL_REQUESTED', 'REVIEW_ACKNOWLEDGED'"
)

# Single-round-trip PostgreSQL fast path: ZERO global advisory lock!
# Lock order strictly matches `maintain_admission_capacity()` trigger:
#   admission_tenant_active -> admission_capacity_shard -> admission_usage -> incident.
# When a tenant row is missing, meta.global_limit changed, or the shard's escrowed quota
# is full, returns `NEED_REBALANCE` so the caller executes exact cross-shard reconciliation.
_PG_ADMIT_FAST_SQL = text(f"""
WITH existing AS (
    SELECT id, request_sha256
    FROM incident
    WHERE tenant_id = CAST(:tenant_id AS varchar(64))
      AND client_key = CAST(:client_key AS varchar(128))
    LIMIT 1
),
meta AS (
    SELECT global_limit
    FROM admission_capacity_meta
    WHERE id = 1 AND global_limit = CAST(:global_limit AS integer)
),
t_lock AS (
    SELECT active_count
    FROM admission_tenant_active
    WHERE tenant_id = CAST(:tenant_id AS varchar(64))
      AND NOT EXISTS (SELECT 1 FROM existing)
      AND EXISTS (SELECT 1 FROM meta)
    FOR UPDATE
),
s_lock AS (
    SELECT s.shard_id, s.active_count, s.quota
    FROM admission_capacity_shard s
    JOIN t_lock t ON t.active_count < CAST(:tenant_limit AS integer)
    WHERE s.shard_id = public.admission_shard_id(CAST(:id AS uuid))
    FOR UPDATE OF s
),
gate AS (
    SELECT
        EXISTS (SELECT 1 FROM existing) AS has_existing,
        EXISTS (SELECT 1 FROM meta) AS meta_ok,
        (SELECT active_count FROM t_lock) AS tenant_active,
        (SELECT active_count FROM s_lock) AS shard_active,
        (SELECT quota FROM s_lock) AS shard_quota
),
slot AS (
    INSERT INTO admission_usage (tenant_id, window_start, accepted)
    SELECT CAST(:tenant_id AS varchar(64)), CAST(:window_start AS timestamptz), 1
    FROM gate
    WHERE NOT has_existing
      AND meta_ok
      AND tenant_active IS NOT NULL
      AND tenant_active < CAST(:tenant_limit AS integer)
      AND shard_active IS NOT NULL
      AND shard_active < shard_quota
    ON CONFLICT (tenant_id, window_start) DO UPDATE
        SET accepted = admission_usage.accepted + 1
        WHERE admission_usage.accepted < CAST(:limit AS integer)
    RETURNING 1
),
ins_inc AS (
    INSERT INTO incident (
        id, tenant_id, client_key, request_sha256, target_id,
        created_by, status_projection, status_version, probe_used
    )
    SELECT
        CAST(:id AS uuid), CAST(:tenant_id AS varchar(64)), CAST(:client_key AS varchar(128)),
        CAST(:request_sha256 AS varchar(64)), CAST(:target_id AS varchar(256)),
        CAST(:created_by AS varchar(48)), 'DISPATCH_PENDING', 1, 0
    FROM slot
    RETURNING
        id, tenant_id, client_key, request_sha256, target_id, created_by,
        status_projection, status_version, created_at, probe_used,
        projector_lock_marker, phase_entered_at, operator_handoff_reason
),
ins_pa AS (
    INSERT INTO policy_assignment (tenant_id, incident_id, policy_id, bundle_id, rollout_id, source)
    SELECT CAST(:tenant_id AS varchar(64)), id, CAST(:policy_id AS varchar(64)), NULL, NULL, 'PINNED_INCUMBENT'
    FROM ins_inc
    RETURNING 1
),
ins_ob AS (
    INSERT INTO outbox (incident_id, kind)
    SELECT id, 'START_WORKFLOW'
    FROM ins_inc
    RETURNING 1
),
ins_ui AS (
    INSERT INTO ui_event (tenant_id, incident_id, kind, projection_version)
    SELECT CAST(:tenant_id AS varchar(64)), id, 'ADMITTED', 1
    FROM ins_inc
    RETURNING 1
),
ntf AS (
    SELECT pg_notify(CAST(:channel AS text), CAST(:payload AS text))
    FROM ins_inc
)
SELECT
    CASE
        WHEN EXISTS (SELECT 1 FROM ins_inc) THEN 'ADMITTED'
        WHEN (SELECT has_existing FROM gate) THEN 'EXISTING'
        WHEN NOT (SELECT meta_ok FROM gate) THEN 'NEED_REBALANCE'
        WHEN (SELECT tenant_active FROM gate) IS NULL THEN 'NEED_TENANT_INIT'
        WHEN (SELECT tenant_active FROM gate) >= CAST(:tenant_limit AS integer) THEN 'TENANT_FULL'
        WHEN (SELECT shard_active FROM gate) IS NULL OR (SELECT shard_active FROM gate) >= (SELECT shard_quota FROM gate) THEN 'NEED_REBALANCE'
        ELSE 'RATE_LIMITED'
    END AS outcome,
    (SELECT id FROM existing) AS existing_id,
    (SELECT count(*) FROM ins_pa) AS _pa_cnt,
    (SELECT count(*) FROM ins_ob) AS _ob_cnt,
    (SELECT count(*) FROM ins_ui) AS _ui_cnt,
    (SELECT count(*) FROM ntf) AS _ntf_cnt,
    i.*
FROM (SELECT 1) AS _one
LEFT JOIN ins_inc i ON true
""")


_PG_REBALANCE_CHECK_SQL = text(f"""
WITH shard_real AS (
    SELECT public.admission_shard_id(id) AS shard_id, count(*)::int AS cnt
    FROM incident
    WHERE status_projection IN ({_ACTIVE_STATES_SQL})
    GROUP BY 1
)
SELECT s.shard_id, COALESCE(r.cnt, 0) AS active_count
FROM admission_capacity_shard s
LEFT JOIN shard_real r ON r.shard_id = s.shard_id
ORDER BY s.shard_id
FOR UPDATE OF s
""")


async def _pg_rebalance_and_init(
    session: AsyncSession,
    *,
    tenant_id: str,
    incident_id: UUID,
    global_limit: int,
) -> None:
    """Reconcile exact counts across all 8 shards and redistribute unused quota.

    Called ONLY on cold start, new-tenant first admission, limit change, or when
    an individual shard exhausts its escrowed quota (never on steady-state fast path).
    Guarantees SUM(quota) == global_limit and exact headroom on the caller's shard.
    """
    await session.execute(text("SELECT pg_advisory_xact_lock(817263)"))
    # Ensure exact tenant row exists (lock order: tenant_active before capacity_shard).
    await session.execute(
        text(f"""
            INSERT INTO admission_tenant_active (tenant_id, active_count)
            SELECT CAST(:tenant_id AS varchar(64)), count(*)::int
            FROM incident
            WHERE tenant_id = CAST(:tenant_id AS varchar(64))
              AND status_projection IN ({_ACTIVE_STATES_SQL})
            ON CONFLICT (tenant_id) DO UPDATE
                SET active_count = EXCLUDED.active_count
        """),
        {"tenant_id": tenant_id},
    )
    shard_rows = (await session.execute(_PG_REBALANCE_CHECK_SQL)).all()
    counts = {int(r.shard_id): int(r.active_count) for r in shard_rows}
    for sid in range(_ADMISSION_SHARD_COUNT):
        counts.setdefault(sid, 0)
    total_active = sum(counts.values())
    avail = max(0, global_limit - total_active)
    target_shard = (incident_id.int >> 112) & 7

    # Distribute `avail` evenly across shards while guaranteeing target_shard gets >= 1 when avail > 0.
    base_share = avail // _ADMISSION_SHARD_COUNT
    rem = avail % _ADMISSION_SHARD_COUNT
    new_quotas: dict[int, int] = {}
    for sid in range(_ADMISSION_SHARD_COUNT):
        offset = (sid - target_shard) % _ADMISSION_SHARD_COUNT
        extra = 1 if offset < rem else 0
        new_quotas[sid] = counts[sid] + base_share + extra

    await session.execute(
        text("""
            INSERT INTO admission_capacity_meta (id, global_limit)
            VALUES (1, CAST(:global_limit AS integer))
            ON CONFLICT (id) DO UPDATE SET global_limit = EXCLUDED.global_limit
        """),
        {"global_limit": global_limit},
    )
    for sid in range(_ADMISSION_SHARD_COUNT):
        await session.execute(
            text("""
                INSERT INTO admission_capacity_shard (shard_id, active_count, quota)
                VALUES (CAST(:sid AS smallint), CAST(:active_count AS integer), CAST(:quota AS integer))
                ON CONFLICT (shard_id) DO UPDATE
                    SET active_count = EXCLUDED.active_count,
                        quota = EXCLUDED.quota
            """),
            {"sid": sid, "active_count": counts[sid], "quota": new_quotas[sid]},
        )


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
                    now_win = datetime.now(UTC).replace(second=0, microsecond=0)
                    params = {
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
                        "policy_id": INCUMBENT_POLICY_ID,
                        "channel": UI_EVENT_NOTIFY_CHANNEL,
                        "payload": f"{tenant_id}:{incident.id}",
                    }
                    # Single-round-trip escrowed fast path (ZERO global advisory lock).
                    row = (await session.execute(_PG_ADMIT_FAST_SQL, params)).mappings().one()
                    outcome = row["outcome"]
                    if outcome in ("NEED_REBALANCE", "NEED_TENANT_INIT"):
                        await _pg_rebalance_and_init(
                            session,
                            tenant_id=tenant_id,
                            incident_id=incident.id,
                            global_limit=global_limit,
                        )
                        row = (await session.execute(_PG_ADMIT_FAST_SQL, params)).mappings().one()
                        outcome = row["outcome"]
                        if outcome == "NEED_REBALANCE":
                            record_incident_admitted("rate_limited")
                            raise RateLimited("global active-incident capacity exhausted")
                    if outcome == "EXISTING":
                        existing = await session.get(Incident, row["existing_id"])
                        if existing.request_sha256 != fingerprint:
                            record_incident_admitted("conflict")
                            raise IdempotencyConflict("idempotency key reused for different payload")
                        record_incident_admitted("idempotent_replay")
                        return existing
                    if outcome == "TENANT_FULL":
                        record_incident_admitted("rate_limited")
                        raise RateLimited("tenant active-incident capacity exhausted")
                    if outcome != "ADMITTED":
                        record_incident_admitted("rate_limited")
                        raise RateLimited("tenant admission limit reached")
                    span_ids = recorded_span_ids(span)
                    if span_ids is not None:
                        await store_trace_ref(session, tenant_id, incident.id, "incident", incident.id, span_ids)
                    inc_cols = {
                        k: v for k, v in row.items()
                        if k not in ("outcome", "existing_id", "_pa_cnt", "_ob_cnt", "_ui_cnt", "_ntf_cnt")
                    }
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
