"""Read-only incident command-center projections; no transition authority."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.adapters.simulator import utc
from backend.incident_coordination import latest_coordination_revision, project_coordination
from backend.lifecycle import ACTIVE_STATES, TERMINAL_STATES
from backend.models import Evidence, Incident, IncidentCoordination, IncidentPlan, TraceRef, UIEvent, UIEventWatermark

WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7)}
STATES = (*ACTIVE_STATES, *TERMINAL_STATES)
SEVERITIES = ("ALL", "UNSET", "SEV1", "SEV2", "SEV3", "SEV4")


def _coord_join():
    return and_(IncidentCoordination.tenant_id == Incident.tenant_id,
                IncidentCoordination.incident_id == Incident.id,
                IncidentCoordination.revision == latest_coordination_revision())


async def _read_snapshot(session):
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))


async def incident_register(session: AsyncSession, tenant: str, *, window="24h", status="ALL",
                            query="", severity="ALL", owner="", limit=50, now=None):
    """Tenant-wide current counts; the register has separate creation-time filters."""
    if window not in (*WINDOWS, "all") or status not in ("ALL", "ACTIVE", *STATES):
        raise ValueError("invalid incident filter")
    if severity not in SEVERITIES or not isinstance(owner, str) or len(owner) > 64:
        raise ValueError("invalid coordination filter")
    if type(limit) is not int or not 1 <= limit <= 50 or not isinstance(query, str) or len(query) > 256:
        raise ValueError("invalid incident query")
    observed = now or datetime.now(timezone.utc)
    if observed.utcoffset() is None:
        raise ValueError("timezone required")
    await _read_snapshot(session)
    scope = (Incident.tenant_id == tenant, Incident.created_at <= observed)
    counts = (await session.execute(select(
        func.count(),
        func.count(case((Incident.status_projection.in_(ACTIVE_STATES), 1))),
        func.count(case((Incident.status_projection == "REVIEW_ACKNOWLEDGED", 1))),
        func.count(case((Incident.status_projection == "INVESTIGATING", 1))),
        func.count(case((IncidentCoordination.acknowledged_at.is_not(None) & Incident.status_projection.in_(ACTIVE_STATES), 1))),
        func.count(case((Incident.status_projection == "AWAITING_APPROVAL", 1))),
        func.count(case(((Incident.status_projection == "VERIFIED")
                         & (Incident.phase_entered_at >= observed - timedelta(days=1))
                         & (Incident.phase_entered_at <= observed), 1))),
    ).select_from(Incident).outerjoin(IncidentCoordination, _coord_join()).where(*scope))).one()
    conditions = list(scope)
    if window != "all":
        conditions.append(Incident.created_at >= observed - WINDOWS[window])
    if status == "ACTIVE":
        conditions.append(Incident.status_projection.in_(ACTIVE_STATES))
    elif status != "ALL":
        conditions.append(Incident.status_projection == status)
    if severity == "UNSET":
        conditions.append(IncidentCoordination.severity.is_(None))
    elif severity != "ALL":
        conditions.append(IncidentCoordination.severity == severity)
    if owner.strip():
        conditions.append(IncidentCoordination.owner_team.icontains(owner.strip(), autoescape=True))
    if query.strip():
        needle = query.strip()
        match = Incident.target_id.icontains(needle, autoescape=True)
        try:
            identity = UUID(needle)
        except ValueError:
            conditions.append(match)
        else:
            conditions.append(or_(match, Incident.id == identity))
    rows = (await session.execute(select(Incident, IncidentCoordination).select_from(Incident)
        .outerjoin(IncidentCoordination, _coord_join()).where(*conditions)
        .order_by(Incident.created_at.desc(), Incident.id.desc()).limit(limit + 1))).all()
    groups = (await session.execute(select(Incident.target_id, func.count().label("count"))
        .where(*scope, Incident.status_projection.in_(ACTIVE_STATES))
        .group_by(Incident.target_id).order_by(func.count().desc(), Incident.target_id).limit(8))).all()
    return {
        "observed_at": observed.isoformat(),
        "counts": dict(zip(("total", "active", "review_acknowledged", "investigating",
                            "acknowledged_active", "awaiting_approval", "verified_24h"), counts, strict=True)),
        "rows": [{"id": str(row.id), "target_id": row.target_id,
                  "status_projection": row.status_projection, "status_version": row.status_version,
                  "created_at": utc(row.created_at).isoformat(),
                  "phase_entered_at": utc(row.phase_entered_at).isoformat(),
                  "coordination": project_coordination(coord, row, observed)} for row, coord in rows[:limit]],
        "truncated": len(rows) > limit,
        "active_target_groups": [{"target": target, "count": count} for target, count in groups],
    }


async def incident_command_detail(session: AsyncSession, tenant: str, incident_id: UUID, *, now=None):
    """Expose only scoped event metadata and evidence counts, not raw payloads."""
    observed = now or datetime.now(timezone.utc)
    await _read_snapshot(session)
    incident = await session.scalar(select(Incident).where(
        Incident.tenant_id == tenant, Incident.id == incident_id))
    if incident is None:
        return None
    scope = (UIEvent.tenant_id == tenant, UIEvent.incident_id == incident_id)
    events = (await session.scalars(select(UIEvent).where(*scope)
        .order_by(UIEvent.id.desc()).limit(51))).all()
    watermark = await session.get(UIEventWatermark, (tenant, incident_id))
    evidence_scope = (Evidence.tenant_id == tenant, Evidence.incident_id == incident_id)
    evidence_count = await session.scalar(select(func.count()).select_from(Evidence).where(*evidence_scope))
    sources = (await session.execute(select(Evidence.source, func.count().label("count"))
        .where(*evidence_scope).group_by(Evidence.source)
        .order_by(func.count().desc(), Evidence.source).limit(8))).all()
    targets = (await session.execute(select(Evidence.target_id, func.count().label("count"))
        .where(*evidence_scope).group_by(Evidence.target_id)
        .order_by(func.count().desc(), Evidence.target_id).limit(9))).all()
    trace_count = await session.scalar(select(func.count()).select_from(TraceRef).where(
        TraceRef.tenant_id == tenant, TraceRef.incident_id == incident_id))
    coordination = (await session.scalars(select(IncidentCoordination).where(
        IncidentCoordination.tenant_id == tenant, IncidentCoordination.incident_id == incident_id
    ).order_by(IncidentCoordination.revision.desc()).limit(21))).all()
    plan = await session.scalar(select(IncidentPlan).where(
        IncidentPlan.tenant_id == tenant, IncidentPlan.incident_id == incident_id))
    return {
        "incident_id": str(incident.id), "status_version": incident.status_version,
        "observed_at": observed.isoformat(),
        "events": [{"id": str(row.id), "kind": row.kind, "created_at": utc(row.created_at).isoformat(),
                    "projection_version": row.projection_version} for row in reversed(events[:50])],
        "timeline_partial": len(events) > 50 or bool(watermark and watermark.last_purged_id > 0),
        "coordination": project_coordination(coordination[0] if coordination else None, incident, observed),
        "coordination_history": [{"revision": row.revision, "severity": row.severity, "owner_team": row.owner_team,
                                  "changed_at": utc(row.changed_at).isoformat(), "changed_by": row.changed_by,
                                  "ack_target_minutes": row.ack_target_minutes, "resolve_target_minutes": row.resolve_target_minutes,
                                  "acknowledged_at": utc(row.acknowledged_at).isoformat() if row.acknowledged_at else None}
                                 for row in reversed(coordination[:20])],
        "coordination_history_partial": len(coordination) > 20,
        "evidence_count": evidence_count,
        "evidence_sources": [{"source": source, "count": count} for source, count in sources],
        "evidence_targets": [{"target": target, "count": count} for target, count in targets[:8]],
        "evidence_targets_partial": len(targets) > 8,
        "trace_ref_count": trace_count,
        "plan": None if plan is None else {"action_id": plan.action_id, "status": plan.status,
                                           "version": plan.version},
    }
