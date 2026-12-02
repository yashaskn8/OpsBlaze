"""PostgreSQL storage of bounded, non-authorizing monitoring summaries."""

from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import MonitoringObservation, MonitoringSource
from backend.monitoring_binding import require_binding
from backend.monitoring_projection import MonitoringSummary, identifier, project


class MonitoringView(BaseModel):
    source_id: str
    snapshot_sha256: str
    observed_at: datetime
    summary: MonitoringSummary


async def check_source(session: AsyncSession, tenant, source, pin, *, lock=False):
    statement = select(MonitoringSource).where(MonitoringSource.source_id == source)
    if lock:
        statement = statement.with_for_update()
    binding = await session.scalar(statement)
    require_binding(binding, tenant, source, pin)


async def insert_cycle(session: AsyncSession, tenant, source, observation, cycle):
    """Caller owns transaction. Database trigger locks the current source binding."""
    tenant, source = identifier(tenant), identifier(source)
    if cycle.get("source_id") != source:
        raise ValueError("cycle source mismatch")
    stamp, summary = project(observation, cycle)
    pin = cycle["snapshot_sha256"]
    data = summary.model_dump()
    # Preserve the immutable legacy representation for non-opt-in sources.
    if data["dashboard"] is None:
        del data["dashboard"]
    else:
        # The same snapshot digest must replay against pre-upgrade dashboard rows.
        for service in data["dashboard"]:
            for metric in ("requests_per_second", "saturation_ratio"):
                if service[metric] is None:
                    del service[metric]
    config_pin = observation["service_evidence"].get("config_sha256")
    if session.get_bind().dialect.name != "postgresql":
        raise ValueError("native PostgreSQL required")
    await check_source(session, tenant, source, config_pin)
    await session.execute(insert(MonitoringObservation).values(
        tenant_id=tenant, source_id=source, snapshot_sha256=pin,
        observed_at=stamp, summary=data, config_sha256=config_pin,
    ).on_conflict_do_nothing(index_elements=["tenant_id", "source_id", "snapshot_sha256"]))
    stored = await session.get(MonitoringObservation, (tenant, source, pin))
    if (stored is None or stored.observed_at != stamp or stored.summary != data
            or stored.config_sha256 != config_pin):
        raise ValueError("conflicting immutable monitoring summary")


async def save_cycle(session: AsyncSession, tenant, source, observation, cycle):
    async with session.begin():
        await insert_cycle(session, tenant, source, observation, cycle)


def _scoped_observations(tenant, source):
    tenant, source = identifier(tenant), identifier(source)
    return select(MonitoringObservation).join(
        MonitoringSource, (MonitoringObservation.source_id == MonitoringSource.source_id)
        & (MonitoringObservation.tenant_id == MonitoringSource.tenant_id)
        & (MonitoringObservation.config_sha256 == MonitoringSource.config_sha256),
    ).where(
        MonitoringSource.enabled.is_(True),
        MonitoringObservation.tenant_id == tenant,
        MonitoringObservation.source_id == source,
    )


def _view(row):
    return MonitoringView(source_id=row.source_id, snapshot_sha256=row.snapshot_sha256,
                          observed_at=row.observed_at, summary=MonitoringSummary.model_validate(row.summary))


async def latest_summary(session: AsyncSession, tenant, source):
    row = await session.scalar(_scoped_observations(tenant, source).order_by(
        MonitoringObservation.observed_at.desc(),
        MonitoringObservation.snapshot_sha256.desc()).limit(1))
    return None if row is None else _view(row)


class MonitoringHistory(BaseModel):
    source_id: str
    window: Literal["1h", "24h", "7d"]
    start_at: datetime
    end_at: datetime
    observations: list[MonitoringView]
    truncated: bool


async def summary_history(session: AsyncSession, tenant, source, window, *, limit=120, now=None):
    """Read a bounded chronological series of actual observations, without interpolation."""
    source = identifier(source)
    durations = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7)}
    if window not in durations or type(limit) is not int or not 1 <= limit <= 120:
        raise ValueError("invalid monitoring history bounds")
    end = datetime.now(timezone.utc) if now is None else now
    if end.tzinfo is None or end.utcoffset() is None:
        raise ValueError("history requires an aware clock")
    start = end - durations[window]
    # The active configuration and tenant are checked on the same SQL statement.
    rows = (await session.scalars(_scoped_observations(tenant, source).where(
        MonitoringObservation.observed_at >= start,
        MonitoringObservation.observed_at <= end,
    ).order_by(MonitoringObservation.observed_at.desc(),
               MonitoringObservation.snapshot_sha256.desc()).limit(limit + 1))).all()
    return MonitoringHistory(source_id=source, window=window, start_at=start, end_at=end,
                             observations=[_view(row) for row in reversed(rows[:limit])],
                             truncated=len(rows) > limit)
