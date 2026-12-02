"""Operator evidence reporting and durable access attribution."""

from collections import Counter
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.lineage_refs import (
    MAX_EVIDENCE_REFS,
    bounded_evidence_refs,
    reference_uuid,
)
from backend.models import (
    Evidence,
    EvidenceAccessAudit,
    HypothesisStep,
    Incident,
    IncidentPlan,
)
from backend.probes.gateway import classify_evidence_freshness
from backend.services import find_incident

MAX_CITATION_RECORDS = 200


async def record_evidence_access(
    session: AsyncSession, tenant_id: str, incident_id: UUID,
    actor: str, action: str, rows: list[tuple[UUID, str]],
) -> None:
    if not rows:
        return
    if len(rows) > MAX_EVIDENCE_REFS:
        raise ValueError("too many evidence accesses for one response")
    session.add_all([
        EvidenceAccessAudit(
            tenant_id=tenant_id, incident_id=incident_id, evidence_id=evidence_id,
            actor=actor[:64], action=action[:24], classification=(classification or "INTERNAL")[:24],
        )
        for evidence_id, classification in rows
    ])
    await session.commit()


async def read_evidence_lifecycle(session: AsyncSession, tenant_id: str, incident_id: UUID) -> dict | None:
    if session.bind.dialect.name == "postgresql":
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    if await find_incident(session, tenant_id, incident_id) is None:
        return None
    now = datetime.now(UTC)
    rows = (await session.scalars(
        select(Evidence).where(Evidence.tenant_id == tenant_id, Evidence.incident_id == incident_id)
        .order_by(Evidence.captured_at.desc(), Evidence.id).limit(MAX_CITATION_RECORDS + 1)
    )).all()
    evidence_complete = len(rows) <= MAX_CITATION_RECORDS
    visible = rows[:MAX_CITATION_RECORDS]
    freshness = Counter(classify_evidence_freshness(row, now=now) for row in visible)
    row_ids = {row.id for row in visible}
    plan_refs = (await session.scalars(select(IncidentPlan.evidence_ids).where(
        IncidentPlan.tenant_id == tenant_id, IncidentPlan.incident_id == incident_id,
    ))).all()
    step_refs = (await session.scalars(
        select(HypothesisStep.evidence_ids).join(Incident, Incident.id == HypothesisStep.incident_id)
        .where(Incident.id == incident_id, Incident.tenant_id == tenant_id)
        .order_by(HypothesisStep.step_no).limit(MAX_CITATION_RECORDS + 1)
    )).all()
    coverage_complete = evidence_complete and len(step_refs) <= MAX_CITATION_RECORDS
    plan_ids = set()
    cited = 0
    for idx, refs in enumerate([*plan_refs, *step_refs[:MAX_CITATION_RECORDS]]):
        candidates, truncated, valid = bounded_evidence_refs(refs, MAX_EVIDENCE_REFS)
        ids = {reference_uuid(item) for item in candidates}
        coverage_complete &= not truncated
        cited += bool(valid and ids and ids <= row_ids)
        if idx < len(plan_refs):
            plan_ids.update(ids & row_ids)
    assertions = len(plan_refs) + len(step_refs)
    audit_filter = (
        EvidenceAccessAudit.tenant_id == tenant_id, EvidenceAccessAudit.incident_id == incident_id,
    )
    audit_count = await session.scalar(select(func.count(EvidenceAccessAudit.id)).where(*audit_filter))
    recent = (await session.scalars(select(EvidenceAccessAudit).where(*audit_filter)
                                    .order_by(EvidenceAccessAudit.accessed_at.desc(), EvidenceAccessAudit.id).limit(20))).all()
    return {
        "incident_id": str(incident_id), "total": len(visible), "evidence_sample_complete": evidence_complete,
        "valid": sum(row.validity == "VALID" for row in visible), "fresh": freshness["FRESH"],
        "stale": freshness["STALE"], "expired": freshness["EXPIRED"], "unavailable": freshness["UNAVAILABLE"],
        "cited_in_plans": len(plan_ids),
        "citation_coverage": {
            "complete": coverage_complete,
            "assertions": assertions if coverage_complete else None,
            "cited_assertions": cited if coverage_complete else None,
            "uncited_assertions": assertions - cited if coverage_complete else None,
        },
        "access_audit_count": audit_count,
        "recent_accesses": [
            {"id": str(item.id), "evidence_id": str(item.evidence_id), "actor": item.actor,
             "action": item.action, "classification": item.classification, "accessed_at": item.accessed_at.isoformat()}
            for item in recent
        ],
    }
