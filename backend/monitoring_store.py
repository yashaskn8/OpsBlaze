"""PostgreSQL storage of bounded, non-authorizing monitoring summaries."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dashboard_projection import (
    PERCENTILES,
    bounded_measurement,
    ordered_latency,
)
from backend.models import MonitoringObservation, MonitoringSource
from backend.monitoring_binding import DIGEST, require_binding
from backend.monitoring_projection import (
    IDENTIFIER,
    MonitoringSummary,
    identifier,
    project,
)

REPOLENS_MONITORING_WITNESS = "REPOLENS_MONITORING"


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


def _legacy_latency_data(data, evidence):
    """Reconstruct only the exact pre-upgrade representation of the pinned input."""
    if "dashboard" not in data:
        return data
    dashboard = []
    for service, name in zip(data["dashboard"], sorted(evidence["services"]), strict=True):
        measured = evidence["dashboard"].get(name, {}).get("measurements", {})
        latency = {key: bounded_measurement(key, measured.get(key)) for key in PERCENTILES}
        values = tuple(latency.values())
        if None in values and not ordered_latency(values):
            service = {**service, **latency}
        dashboard.append(service)
    return {**data, "dashboard": dashboard}


def _read_summary(data):
    """Drop only legacy contradictory partial percentiles; keep immutable rows untouched."""
    dashboard = data.get("dashboard") if isinstance(data, dict) else None
    if isinstance(dashboard, list) and 1 <= len(dashboard) <= 8:
        clean = []
        for service in dashboard:
            if isinstance(service, dict) and all(key in service for key in PERCENTILES):
                values = tuple(service[key] for key in PERCENTILES)
                if (None in values and all(value is None or bounded_measurement(key, value) is not None
                                           for key, value in zip(PERCENTILES, values, strict=True))
                        and not ordered_latency(values)):
                    service = {**service, **dict.fromkeys(PERCENTILES)}
            clean.append(service)
        data = {**data, "dashboard": clean}
    return MonitoringSummary.model_validate(data)


async def insert_cycle(session: AsyncSession, tenant, source, observation, cycle):
    """Caller owns transaction. Database trigger locks the current source binding."""
    tenant, source = identifier(tenant), identifier(source)
    if cycle.get("source_id") != source:
        raise ValueError("cycle source mismatch")
    stamp, summary = project(observation, cycle)
    pin = cycle["snapshot_sha256"]
    data = summary.model_dump()
    if data["repolens_http_success"] is None:
        del data["repolens_http_success"]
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
    if (stored is None or stored.observed_at != stamp or stored.config_sha256 != config_pin
            or (stored.summary != data and stored.summary != _legacy_latency_data(data, observation["service_evidence"]))):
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


def _view(row, *, sqlite_read=False):
    stamp = row.observed_at
    if stamp.tzinfo is None and sqlite_read:
        # project() stores an aware UTC timestamp. SQLite's DateTime
        # representation drops that zone in disposable read projections.
        # Reattach its storage convention only on this read path; do not
        # accept naive timestamps from PostgreSQL or change the stored row.
        stamp = stamp.replace(tzinfo=UTC)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("stored monitoring observation timezone required")
    return MonitoringView(source_id=row.source_id, snapshot_sha256=row.snapshot_sha256,
                          observed_at=stamp, summary=_read_summary(row.summary))


async def latest_summary(session: AsyncSession, tenant, source):
    row = await session.scalar(_scoped_observations(tenant, source).order_by(
        MonitoringObservation.observed_at.desc(),
        MonitoringObservation.snapshot_sha256.desc()).limit(1))
    return None if row is None else _view(row, sqlite_read=session.get_bind().dialect.name == "sqlite")


async def repolens_witness_pair(session, tenant, source, before_pin, after_pin, *, latest=False):
    """Resolve approved, directly collected HTTP success observations by digest."""
    if (not source.startswith("repolens-") or not IDENTIFIER.fullmatch(source) or before_pin == after_pin
            or not all(isinstance(pin, str) and DIGEST.fullmatch(pin) for pin in (before_pin, after_pin))):
        return None
    scoped = _scoped_observations(tenant, source)
    if latest:
        # The immutable observation insert trigger locks the same source row.
        binding = await session.scalar(select(MonitoringSource).where(
            MonitoringSource.source_id == source, MonitoringSource.tenant_id == tenant,
            MonitoringSource.enabled.is_(True),
        ).with_for_update())
        if binding is None:
            return None
    rows = (await session.scalars(scoped.where(
        MonitoringObservation.snapshot_sha256.in_((before_pin, after_pin)),
    ).execution_options(populate_existing=True))).all()
    pinned = {row.snapshot_sha256: row for row in rows}
    if len(pinned) != 2:
        return None
    sqlite_read = session.get_bind().dialect.name == "sqlite"
    before = _view(pinned[before_pin], sqlite_read=sqlite_read)
    after = _view(pinned[after_pin], sqlite_read=sqlite_read)
    if (before.observed_at >= after.observed_at or before.summary.repolens_http_success != 0
            or after.summary.repolens_http_success != 1 or after.summary.decision != "NO_ACTIVE_ALERTS" or any(
                v.summary.review_kind != "LOCAL_RULE_TRIAGE" or not v.summary.telemetry_complete
                for v in (before, after)
            )):
        return None
    if latest and await session.scalar(scoped.where(
        MonitoringObservation.observed_at >= after.observed_at,
        MonitoringObservation.snapshot_sha256 != after_pin,
    ).limit(1)) is not None:
        return None
    return before, after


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
    end = datetime.now(UTC) if now is None else now
    if end.tzinfo is None or end.utcoffset() is None:
        raise ValueError("history requires an aware clock")
    # Bind a UTC instant consistently. SQLite drops the offset from aware
    # datetime parameters, so preserving the caller's wall clock here selects
    # a different range even when the supplied instant is identical.
    end = end.astimezone(UTC)
    start = end - durations[window]
    # The active configuration and tenant are checked on the same SQL statement.
    rows = (await session.scalars(_scoped_observations(tenant, source).where(
        MonitoringObservation.observed_at >= start,
        MonitoringObservation.observed_at <= end,
    ).order_by(MonitoringObservation.observed_at.desc(),
               MonitoringObservation.snapshot_sha256.desc()).limit(limit + 1))).all()
    sqlite_read = session.get_bind().dialect.name == "sqlite"
    return MonitoringHistory(source_id=source, window=window, start_at=start, end_at=end,
                             observations=[_view(row, sqlite_read=sqlite_read) for row in reversed(rows[:limit])],
                             truncated=len(rows) > limit)
