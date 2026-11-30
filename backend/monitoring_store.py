"""PostgreSQL storage of bounded, non-authorizing monitoring summaries."""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import MonitoringObservation
from backend.monitoring_projection import MonitoringSummary, identifier, project


class MonitoringView(BaseModel):
    source_id: str
    snapshot_sha256: str
    observed_at: datetime
    summary: MonitoringSummary


async def save_cycle(session: AsyncSession, tenant, source, observation, cycle):
    tenant, source = identifier(tenant), identifier(source)
    if cycle.get("source_id") != source:
        raise ValueError("cycle source mismatch")
    stamp, summary = project(observation, cycle)
    pin = cycle["snapshot_sha256"]
    data = summary.model_dump()
    if session.get_bind().dialect.name != "postgresql":
        raise ValueError("native PostgreSQL required")
    async with session.begin():
        await session.execute(insert(MonitoringObservation).values(
            tenant_id=tenant, source_id=source, snapshot_sha256=pin,
            observed_at=stamp, summary=data,
        ).on_conflict_do_nothing(index_elements=["tenant_id", "source_id", "snapshot_sha256"]))
        stored = await session.get(MonitoringObservation, (tenant, source, pin))
        if stored is None or stored.observed_at != stamp or stored.summary != data:
            raise ValueError("conflicting immutable monitoring summary")


async def latest_summary(session: AsyncSession, tenant, source):
    tenant, source = identifier(tenant), identifier(source)
    row = await session.scalar(select(MonitoringObservation).where(
        MonitoringObservation.tenant_id == tenant,
        MonitoringObservation.source_id == source,
    ).order_by(MonitoringObservation.observed_at.desc(),
               MonitoringObservation.snapshot_sha256.desc()).limit(1))
    if row is None:
        return None
    return MonitoringView(source_id=row.source_id, snapshot_sha256=row.snapshot_sha256,
                          observed_at=row.observed_at, summary=MonitoringSummary.model_validate(row.summary))
