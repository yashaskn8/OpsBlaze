"""Short, fenced claims for the two disjoint durable outbox consumers.

Temporal dispatch and local experience projection have deliberately separate
claim domains. An unfinished memory projection must not block a later
workflow signal; projection itself still waits for prior workflow signals.
"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from backend.models import Incident, OutboxEntry
from backend.workers.outbox_timing import MAX_BATCH_SIZE, temporal_claim_delay

OutboxDomain = Literal["temporal", "experience"]
Claim = tuple[int, str, str, str, dict | None, int]


async def claim_intent_batch(
    sessions: async_sessionmaker[AsyncSession],
    tenant_filter: str | None = None,
    *,
    domain: OutboxDomain = "temporal",
    incident_filter: UUID | None = None,
    limit: int = 10,
) -> list[Claim]:
    """Claim up to `limit` causally ready outbox intents across distinct incidents."""
    if incident_filter is not None and tenant_filter is None:
        raise ValueError("an incident scope requires a tenant scope")
    if domain not in ("temporal", "experience"):
        raise ValueError("unrecognized outbox consumer domain")
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH_SIZE:
        raise ValueError("outbox claim batch limit must be between 1 and 20")
    now = datetime.now(UTC)
    start = aliased(OutboxEntry)
    older = aliased(OutboxEntry)
    older_predicates = [
        older.incident_id == OutboxEntry.incident_id,
        older.id < OutboxEntry.id,
        older.delivered_at.is_(None),
        older.dead_lettered_at.is_(None),
    ]
    if domain == "temporal":
        # A consented projection is orthogonal to workflow signal ordering.
        older_predicates.append(older.kind != "PROJECT_EXPERIENCE")
    earlier_pending = (
        select(older.id).where(*older_predicates)
        .correlate(OutboxEntry).exists()
    )
    start_delivered = (
        select(start.id).where(
            start.incident_id == OutboxEntry.incident_id,
            start.kind == "START_WORKFLOW",
            start.delivered_at.is_not(None),
        ).correlate(OutboxEntry).exists()
    )
    kind_guard = (
        OutboxEntry.kind == "PROJECT_EXPERIENCE"
        if domain == "experience"
        else OutboxEntry.kind != "PROJECT_EXPERIENCE"
    )
    async with sessions() as session:
        # The restricted PostgreSQL projector sees only local projection
        # rows. A SECURITY DEFINER boolean probe checks hidden earlier
        # Temporal signals without exposing their payloads or identities.
        if domain == "experience" and session.bind.dialect.name == "postgresql":
            ordering_guard = func.projector_intent_ready(
                OutboxEntry.incident_id, OutboxEntry.id,
            )
        else:
            ordering_guard = and_(
                ~earlier_pending,
                or_(OutboxEntry.kind == "START_WORKFLOW", start_delivered),
            )
        async with session.begin():
            stmt = (
                select(OutboxEntry, Incident.tenant_id)
                .join(Incident, Incident.id == OutboxEntry.incident_id)
                .where(
                    kind_guard,
                    OutboxEntry.delivered_at.is_(None),
                    OutboxEntry.dead_lettered_at.is_(None),
                    OutboxEntry.available_at <= now,
                    ordering_guard,
                )
                .order_by(OutboxEntry.id)
                # The ordering guard yields at most one ready intent per incident.
                # Lock only the rows we will claim; overfetching starves concurrent claimers.
                .limit(limit)
                .with_for_update(of=OutboxEntry, skip_locked=True)
            )
            if tenant_filter is not None:
                stmt = stmt.where(Incident.tenant_id == tenant_filter)
            if incident_filter is not None:
                stmt = stmt.where(OutboxEntry.incident_id == incident_filter)
            rows = (await session.execute(stmt)).all()
            if not rows:
                return []
            claims: list[Claim] = []
            seen_incidents: set[UUID] = set()
            claimed_at = datetime.now(UTC)
            updates_by_attempt: dict[int, list[int]] = {}
            for entry, tenant_id in rows:
                # Preserve causal per-incident ordering: at most one intent per incident.
                if entry.incident_id in seen_incidents:
                    continue
                seen_incidents.add(entry.incident_id)
                next_attempt = entry.attempt + 1
                updates_by_attempt.setdefault(next_attempt, []).append(entry.id)
                claims.append((
                    entry.id, tenant_id, str(entry.incident_id),
                    entry.kind, entry.payload, next_attempt,
                ))
                if len(claims) >= limit:
                    break
            won: set[int] = set()
            for next_attempt, entry_ids in updates_by_attempt.items():
                if domain == "temporal":
                    delay = temporal_claim_delay(next_attempt, limit)
                else:
                    delay = min(300, 2 ** min(next_attempt, 8))
                # SKIP LOCKED is an optimization. Ownership is established
                # by this fenced write, not by the earlier candidate read
                # (SQLite does not implement SELECT FOR UPDATE).
                result = await session.scalars(
                    update(OutboxEntry)
                    .where(
                        OutboxEntry.id.in_(entry_ids),
                        OutboxEntry.attempt == next_attempt - 1,
                        OutboxEntry.available_at <= now,
                        OutboxEntry.delivered_at.is_(None),
                        OutboxEntry.dead_lettered_at.is_(None),
                    )
                    .values(
                        attempt=next_attempt,
                        available_at=claimed_at + timedelta(seconds=delay),
                    )
                    .returning(OutboxEntry.id)
                    .execution_options(synchronize_session=False)
                )
                won.update(result.all())
            return [claim for claim in claims if claim[0] in won]


async def claim_intent(
    sessions: async_sessionmaker[AsyncSession],
    tenant_filter: str | None = None,
    *,
    domain: OutboxDomain = "temporal",
    incident_filter: UUID | None = None,
) -> Claim | None:
    batch = await claim_intent_batch(
        sessions, tenant_filter=tenant_filter, domain=domain, limit=1, incident_filter=incident_filter,
    )
    return batch[0] if batch else None


async def acknowledge_claim(
    sessions: async_sessionmaker[AsyncSession],
    claim: Claim,
) -> bool:
    """A stale consumer must not acknowledge a newer claim or terminal item."""
    return await acknowledge_claims(sessions, [claim]) == 1


async def acknowledge_claims(
    sessions: async_sessionmaker[AsyncSession],
    claims: list[Claim],
) -> int:
    """Batch-acknowledge delivered claims in a single transaction using CAS guards."""
    if not claims:
        return 0
    now = datetime.now(UTC)
    acknowledged = 0
    async with sessions() as session, session.begin():
        for claim in sorted(claims, key=lambda item: item[0]):
            result = await session.execute(
                update(OutboxEntry)
                .where(
                    OutboxEntry.id == claim[0],
                    OutboxEntry.incident_id == UUID(claim[2]),
                    # Carry tenant ownership through the final write, not
                    # just the earlier claim. Stale/mixed envelopes fail closed.
                    select(Incident.id).where(
                        Incident.id == OutboxEntry.incident_id,
                        Incident.tenant_id == claim[1],
                    ).correlate(OutboxEntry).exists(),
                    OutboxEntry.kind == claim[3],
                    OutboxEntry.delivered_at.is_(None),
                    OutboxEntry.dead_lettered_at.is_(None),
                    OutboxEntry.attempt == claim[5],
                )
                .values(delivered_at=now)
            )
            acknowledged += result.rowcount or 0
    return acknowledged
