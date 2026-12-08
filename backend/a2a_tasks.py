"""A2A admissions use the native incident outbox and keep artifacts tenant scoped."""
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import case, func, select, text

from backend.evidence_reporting import record_evidence_access
from backend.models import A2ATask, Evidence, Incident
from backend.monitoring_store import latest_summary
from backend.probes.gateway import classify_evidence_freshness
from backend.probes.operational_targets import get_operational_target
from backend.schemas import IncidentCreate
from backend.services import IdempotencyConflict, RateLimited, admit_incident
from backend.settings import get_settings
from backend.telemetry import trace_operation

INVESTIGATE = "investigate-incident"
FORENSICS = "forensic-evidence"
HEALTH = "service-health"
MISSING = object()
STATE = case(
    (A2ATask.skill != INVESTIGATE, "COMPLETED"),
    (Incident.status_projection == "DISPATCH_PENDING", "SUBMITTED"),
    (Incident.status_projection.in_(("INVESTIGATING", "CANCEL_REQUESTED")), "WORKING"),
    (Incident.status_projection == "NEEDS_REVIEW", "COMPLETED"),
    (Incident.status_projection == "CANCELLED", "CANCELED"),
    else_="FAILED",
)
UPDATED = func.coalesce(Incident.phase_entered_at, A2ATask.created_at)


def scoped_tasks(tenant, owner):
    return select(A2ATask, Incident, STATE.label("state"), UPDATED.label("updated")).outerjoin(
        Incident, (Incident.id == A2ATask.incident_id) & (Incident.tenant_id == A2ATask.tenant_id),
    ).where(A2ATask.tenant_id == tenant, A2ATask.owner == owner)


def source_available(settings):
    return settings.a2a_enabled and settings.environment == "development"


async def run_admitted_investigation(sessions, session, incident):
    from backend.investigator.runtime_causal import inspect_operational_incident

    settings = get_settings()
    if not source_available(settings):
        return "ABSTAINED"
    task = await session.scalar(select(A2ATask).where(
        A2ATask.incident_id == incident.id, A2ATask.tenant_id == incident.tenant_id,
        A2ATask.skill == INVESTIGATE,
    ))
    if (task is None or not task.binding or task.resource != incident.target_id
            or settings.a2a_peer_sha256.get(task.tenant_id) != task.owner):
        return "ABSTAINED"
    tenant, incident_id, binding = task.tenant_id, incident.id, task.binding
    await session.close()
    with trace_operation("opsblaze.a2a.investigate", incident_id=incident_id) as span:
        span.set_attribute("opsblaze.a2a.target_revision", binding)
        if settings.a2a_revision:
            span.set_attribute("opsblaze.a2a.revision", settings.a2a_revision)
        await inspect_operational_incident(
            sessions, tenant, incident_id, allow_memory=False, expected_target_revision=binding,
        )
    return "ABSTAINED"


async def admit_task(session, tenant, owner, message_id, skill, resource, settings):
    def replay(task):
        if (task.skill, task.resource) != (skill, resource):
            raise IdempotencyConflict("messageId already identifies a different request")
        return task.id

    async with session.begin():
        # Same scope as ListTasks. In production this adapter is disabled.
        existing = await session.scalar(select(A2ATask).where(
            A2ATask.tenant_id == tenant, A2ATask.owner == owner, A2ATask.message_id == message_id,
        ))
        if existing is not None:
            return replay(existing)

    task = A2ATask(
        id=uuid4(), tenant_id=tenant, owner=owner, message_id=message_id, skill=skill,
        resource=resource, created_at=datetime.now(UTC),
    )
    if skill == INVESTIGATE:
        target = get_operational_target(tenant, resource)
        if target is None:
            return MISSING
        task.binding = target.revision

        def stage(incident):
            task.incident_id = incident.id
            session.add(task)

        # An unlinked native admission with the same key fails closed below.
        key_scope = hashlib.sha256(f"{owner}:{message_id}".encode()).hexdigest()
        incident = await admit_incident(
            session, tenant, f"a2a:{key_scope}", IncidentCreate(target_id=resource),
            created_by=f"a2a:{owner[:32]}", settings=settings, stage_admission=stage,
        )
        stored = await session.scalar(select(A2ATask).where(
            A2ATask.tenant_id == tenant, A2ATask.owner == owner, A2ATask.incident_id == incident.id,
        ))
        if stored is None:
            raise IdempotencyConflict("existing admission is outside A2A")
        return replay(stored)

    async with session.begin():
        await session.execute(text("SELECT pg_advisory_xact_lock(817264)"))
        existing = await session.scalar(select(A2ATask).where(
            A2ATask.tenant_id == tenant, A2ATask.owner == owner, A2ATask.message_id == message_id,
        ))
        if existing is not None:
            return replay(existing)
        if skill == FORENSICS:
            row = await session.scalar(select(Evidence).where(
                Evidence.tenant_id == tenant, Evidence.id == UUID(resource),
            ))
            if row is None:
                return MISSING
            task.binding = row.sha256
        else:
            view = await latest_summary(session, tenant, resource)
            if view is None:
                return MISSING
            task.binding = view.snapshot_sha256
        recent = await session.scalar(select(func.count(A2ATask.id)).where(
            A2ATask.tenant_id == tenant, A2ATask.owner == owner,
            A2ATask.created_at >= task.created_at - timedelta(minutes=1),
        ))
        if recent >= settings.admission_limit_per_minute:
            raise RateLimited("A2A admission limit reached")
        session.add(task)
    return task.id


async def artifact_payload(task, incident):
    from backend.database import get_session_maker
    from backend.workbench import read_investigation

    tenant = task.tenant_id
    result = {"skill": task.skill, "effectAuthority": "NONE"}
    async with get_session_maker()() as session:
        if task.skill == INVESTIGATE:
            report = await read_investigation(
                session, tenant, incident.id, get_settings().max_probe_calls_per_incident,
                audit_actor=f"a2a:{task.owner[:32]}",
            )
            if report:
                result.update(
                    incidentId=str(incident.id), targetRevision=task.binding,
                    assessment=report["latest_assessment"], probeBudget=report["probe_budget"],
                    steps=[{
                        "decision": step["decision"],
                        "hypotheses": step["competing_hypotheses"],
                        "evidenceIds": [evidence["id"] for evidence in step["evidence"]],
                    } for step in report["steps"]],
                )
                return result
        elif task.skill == FORENSICS:
            row = await session.scalar(select(Evidence).where(
                Evidence.tenant_id == tenant, Evidence.id == UUID(task.resource), Evidence.sha256 == task.binding,
            ))
            if row is not None and classify_evidence_freshness(row) in {"FRESH", "STALE"}:
                result.update(evidenceId=str(row.id), incidentId=str(row.incident_id), sha256=row.sha256,
                              source=row.source, sourceVersion=row.source_version, capturedAt=row.captured_at.isoformat())
                await record_evidence_access(session, tenant, row.incident_id, f"a2a:{task.owner[:32]}",
                                             "A2A_FORENSICS", [(row.id, row.classification)])
                return result
        else:
            view = await latest_summary(session, tenant, task.resource)
            if view is not None and view.snapshot_sha256 == task.binding:
                summary = view.summary
                observed_at = view.observed_at
                fresh = timedelta(0) <= datetime.now(UTC) - observed_at <= timedelta(minutes=5)
                result.update(sourceId=view.source_id, snapshotSha256=view.snapshot_sha256,
                              observedAt=observed_at.isoformat(),
                              available=summary.telemetry_complete and fresh,
                              decision=summary.decision if summary.telemetry_complete and fresh else "INSUFFICIENT_TELEMETRY")
                return result
    return {**result, "available": False, "decision": "INSUFFICIENT_EVIDENCE"}
