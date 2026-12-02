"""Bounded, read-only governance and operational awareness projections."""
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import String, and_, cast, func, literal, null, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from backend.adapters.simulator import utc
from backend.incident_coordination import (
    latest_coordination_revision,
    project_coordination,
)
from backend.lifecycle import ACTIVE_STATES
from backend.models import (
    ApprovalGrant,
    ApprovalRevocation,
    Evidence,
    EvidenceAccessAudit,
    Incident,
    IncidentCoordination,
    IncidentPlan,
    ModelAdvisory,
    MonitoringObservation,
    MonitoringSource,
    OutcomeRevision,
    ProbeCall,
    TraceRef,
    UIEvent,
)

AUDIT_CATEGORIES = ("events", "coordination", "approvals", "revocations", "evidence", "outcomes")
WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7)}


def _public_audit_actor(value):
    """Only emit credential classes and the existing authenticated pseudonym format."""
    if value in ("DEV_OPERATOR_CREDENTIAL", "DEV_REVIEWER_CREDENTIAL"):
        return value
    if isinstance(value, str) and re.fullmatch(r"oidc:[0-9a-f]{32}", value):
        return value
    return None


async def audit_page(session: AsyncSession, tenant: str, category: str, window: str, limit: int, now=None, *, cursor=None, query=""):
    """Each source has a bounded, stable ordering. Never expose reasons or raw evidence."""
    if (category not in AUDIT_CATEGORIES or window not in WINDOWS or type(limit) is not int
            or not 1 <= limit <= 50 or not isinstance(query, str) or len(query) > 128):
        raise ValueError("invalid audit bounds")
    end = now or datetime.now(UTC)
    term = query.strip()
    scope = hashlib.sha256(json.dumps([tenant, category, window, limit, term], separators=(",", ":")).encode()).hexdigest()
    after = None
    if cursor is not None:
        if not isinstance(cursor, str) or len(cursor) > 180:
            raise ValueError("invalid audit cursor")
        raw_end, incident_id, record_id, cursor_scope = cursor.split("!")
        cursor_end = datetime.fromisoformat(raw_end)
        if cursor_end.utcoffset() != timedelta(0) or cursor_end > end or cursor_scope != scope:
            raise ValueError("invalid audit cursor scope")
        end = cursor_end
        if (incident_id, record_id) != ("-", "-"):
            if category in ("events", "coordination"):
                if not re.fullmatch(r"[1-9][0-9]{0,18}", record_id) or int(record_id) > 9223372036854775807:
                    raise ValueError("invalid audit record cursor")
                key = int(record_id)
                if category == "coordination" and key > 1000:
                    raise ValueError("invalid coordination revision")
            else:
                key = UUID(record_id)
            after = UUID(incident_id), key
    try:
        start = end - WINDOWS[window]
    except OverflowError as exc:
        raise ValueError("invalid audit cursor window") from exc
    if category == "events":
        m = UIEvent
        statement = select(m.incident_id, m.created_at, m.kind, m.id).where(m.tenant_id == tenant)
        stamp, tie = m.created_at, m.id
        actor = null()
    elif category == "coordination":
        m = IncidentCoordination
        statement = select(m.incident_id, m.changed_at, m.severity, m.revision).where(m.tenant_id == tenant)
        stamp, tie = m.changed_at, m.incident_id
        actor = m.changed_by
    elif category in ("approvals", "revocations"):
        m = ApprovalGrant
        p = IncidentPlan
        if category == "approvals":
            statement = select(p.incident_id, m.created_at, m.decision, m.id).select_from(m).join(p, and_(p.id == m.plan_id, p.tenant_id == tenant)).where(m.tenant_id == tenant)
            stamp, tie = m.created_at, m.id
            actor = m.reviewer_id
        else:
            v = ApprovalRevocation
            statement = select(p.incident_id, v.created_at, literal("APPROVAL_REVOKED"), v.id).select_from(v).join(m, and_(m.id == v.approval_id, m.tenant_id == tenant)).join(p, and_(p.id == m.plan_id, p.tenant_id == tenant)).where(v.tenant_id == tenant)
            stamp, tie = v.created_at, v.id
            actor = v.revoked_by
    elif category == "evidence":
        m = EvidenceAccessAudit
        statement = select(m.incident_id, m.accessed_at, m.action, m.id).where(m.tenant_id == tenant)
        stamp, tie = m.accessed_at, m.id
        actor = m.actor
    else:
        m = OutcomeRevision
        statement = select(m.incident_id, m.created_at, m.label, m.id).where(m.tenant_id == tenant)
        stamp, tie = m.created_at, m.id
        actor = m.reviewer_id
    # A tenant-scoped parent join also rejects inconsistent foreign-key rows.
    incident_column = statement.selected_columns[0]
    statement = statement.where(select(Incident.id).where(
        Incident.id == incident_column, Incident.tenant_id == tenant).exists())
    record_column = statement.selected_columns[3]
    scoped = statement.where(stamp >= start, stamp <= end)
    if term:
        event = func.coalesce(statement.selected_columns[2], "SEVERITY_UNSET")
        matches = [event.icontains(term.replace(" ", "_"), autoescape=True)]
        canonical = term.replace("-", "")
        if canonical:
            matches.extend(func.replace(cast(column, String), "-", "").icontains(canonical, autoescape=True)
                           for column in (incident_column, record_column))
        if _public_audit_actor(term):
            matches.append(actor == term)
        scoped = scoped.where(or_(*matches))
    order = (stamp, tie, record_column) if category == "coordination" else (stamp, tie)
    if after is not None:
        # Query through the same source and parent scope, comparing the exact stored timestamp.
        boundary = scoped.with_only_columns(stamp).where(incident_column == after[0], record_column == after[1])
        if await session.scalar(boundary) is None:
            raise ValueError("audit cursor record unavailable")
        keys = after if category == "coordination" else (after[1],)
        scoped = scoped.where(tuple_(*order) < tuple_(boundary.scalar_subquery(), *keys))
    rows = (await session.execute(scoped.add_columns(actor).order_by(*(item.desc() for item in order)).limit(limit + 1))).all()

    def token(incident, key):
        return f"{utc(end).isoformat()}!{incident}!{key}!{scope}"

    more = len(rows) > limit
    last = rows[limit - 1] if more else None
    return {"category": category, "window": window, "start_at": start.isoformat(), "end_at": end.isoformat(),
            "page_cursor": token(*(after or ("-", "-"))),
            "next_cursor": token(last[0], last[3]) if last else None,
            "truncated": more, "records": [
                {"incident_id": str(incident), "at": utc(at).isoformat(), "record_id": str(key),
                 "event": event or "SEVERITY_UNSET",
                 "actor": _public_audit_actor(identity)}
                for incident, at, event, key, identity in rows[:limit]]}


async def attention_page(session: AsyncSession, tenant: str, limit: int, now=None):
    """Current review queue, grouped by incident, never an external notification delivery."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("invalid attention bounds")
    observed = now or datetime.now(UTC)
    # Restrict to active incidents, not stale terminal review plans.
    scope = (Incident.tenant_id == tenant, Incident.status_projection.in_(ACTIVE_STATES),
             Incident.created_at <= observed)
    join = and_(IncidentCoordination.tenant_id == Incident.tenant_id,
                IncidentCoordination.incident_id == Incident.id,
                IncidentCoordination.revision == latest_coordination_revision())
    # Bound candidates and explicitly disclose omission, not a full backlog count.
    rows = (await session.execute(select(Incident, IncidentCoordination).select_from(Incident)
        .outerjoin(IncidentCoordination, join).where(*scope)
        .order_by(Incident.created_at.asc(), Incident.id.asc()).limit(limit + 1))).all()
    records = []
    for incident, coord in rows[:limit]:
        projection = project_coordination(coord, incident, observed)
        reasons = []
        if incident.status_projection == "AWAITING_APPROVAL":
            reasons.append("AWAITING_APPROVAL")
        if projection["owner_team"] is None:
            reasons.append("UNASSIGNED")
        for name, reason in (("ack_target", "ACK_OVERDUE"), ("resolve_target", "RESOLVE_OVERDUE")):
            if projection[name] and projection[name]["state"] == "OVERDUE":
                reasons.append(reason)
        if reasons:
            records.append({"incident_id": str(incident.id), "target_id": incident.target_id,
                            "reasons": reasons, "severity": projection["severity"]})
    return {"observed_at": observed.isoformat(), "scanned": min(len(rows), limit),
            "truncated": len(rows) > limit, "records": records}


async def source_inventory(session: AsyncSession, tenant: str, limit: int, now=None):
    """Tenant-approved bindings only; omit roles, config digest and endpoints."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("invalid source bounds")
    observed = now or datetime.now(UTC)
    s, o = MonitoringSource, MonitoringObservation
    latest = (select(func.max(o.observed_at)).where(o.tenant_id == s.tenant_id,
        o.source_id == s.source_id, o.config_sha256 == s.config_sha256,
        o.observed_at <= observed).correlate(s).scalar_subquery())
    rows = (await session.execute(select(s.source_id, latest.label("last_seen")).where(
        s.tenant_id == tenant, s.enabled.is_(True)).order_by(s.source_id).limit(limit + 1))).all()
    return {"observed_at": observed.isoformat(), "truncated": len(rows) > limit,
            "sources": [{"source_id": source, "last_seen": utc(stamp).isoformat() if stamp else None}
                        for source, stamp in rows[:limit]]}


async def activity_report(session: AsyncSession, tenant: str, window: str, now=None):
    """Count retained activity in a fixed time window; not throughput or AI accuracy."""
    if window not in WINDOWS:
        raise ValueError("invalid report window")
    end = now or datetime.now(UTC)
    start = end - WINDOWS[window]
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy import text
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    async def count(model, stamp):
        scope = [stamp >= start, stamp <= end]
        if model is not ProbeCall:
            scope.append(model.tenant_id == tenant)
        if model is not Incident:
            scope.append(select(Incident.id).where(Incident.id == model.incident_id,
                                                   Incident.tenant_id == tenant).exists())
        return await session.scalar(select(func.count()).select_from(model).where(*scope))
    counts = {
        "incidents_created": await count(Incident, Incident.created_at),
        "probe_records": await count(ProbeCall, ProbeCall.created_at),
        "advisory_records": await count(ModelAdvisory, ModelAdvisory.created_at),
        "evidence_records": await count(Evidence, Evidence.captured_at),
        "operational_events": await count(UIEvent, UIEvent.created_at),
        "outcome_revisions": await count(OutcomeRevision, OutcomeRevision.created_at),
    }
    counts["trace_refs_for_new_incidents"] = await session.scalar(select(func.count()).select_from(TraceRef)
        .join(Incident, and_(Incident.id == TraceRef.incident_id, Incident.tenant_id == tenant))
        .where(TraceRef.tenant_id == tenant, Incident.created_at >= start, Incident.created_at <= end))
    s, o = MonitoringSource, MonitoringObservation
    counts["monitoring_observations"] = await session.scalar(select(func.count()).select_from(o)
        .join(s, and_(s.tenant_id == o.tenant_id, s.source_id == o.source_id,
                      s.config_sha256 == o.config_sha256))
        .where(o.tenant_id == tenant, s.enabled.is_(True), o.observed_at >= start, o.observed_at <= end))
    return {"window": window, "start_at": start.isoformat(), "end_at": end.isoformat(), "counts": counts}
