"""P1 bounded operator view over authoritative incident records."""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.evidence_reporting import record_evidence_access
from backend.handoff import DEFAULT_HANDOFF_STEPS
from backend.lineage_refs import (
    MAX_EVIDENCE_REFS,
    bounded_evidence_refs,
    reference_uuid,
)
from backend.models import (
    DecisionAssessment,
    EffectReceipt,
    Evidence,
    HypothesisStep,
    ModelAdvisory,
)
from backend.outcomes import recorded_recovery_timing
from backend.probes.gateway import evidence_display
from backend.schemas import IncidentView
from backend.services import find_incident

STEP_LIMIT = 20
LAB_CAUSES = ("simulated_target_unhealthy", "no_simulated_fault")
HYPOTHESIS_CAUSES = (*LAB_CAUSES, "source_unavailable", "transient_or_version_drift")
HYPOTHESIS_STATUSES = ("SUPPORTED", "CANDIDATE", "REFUTED")
ADVISORY_FALLBACK_REASONS = {
    "FAILED": {"UNCONFIRMED", "PROVIDER_UNAVAILABLE", "PROVIDER_TIMEOUT", "INVALID_RESPONSE", "BUDGET_EXCEEDED"},
    "SKIPPED": {"BUDGET_DENIED", "DISABLED", "CONTEXT_UNAVAILABLE"},
}


def project_hypotheses(values: object, scoped_ids: set[UUID]) -> tuple[list[dict], bool]:
    if not isinstance(values, list):
        return [], False
    hypotheses = {}
    incomplete = False
    for value in values[:len(HYPOTHESIS_CAUSES)]:
        if not isinstance(value, dict):
            continue
        cause, status = value.get("cause"), value.get("status")
        if cause not in HYPOTHESIS_CAUSES or status not in HYPOTHESIS_STATUSES or cause in hypotheses:
            continue
        hypothesis = {"cause": cause, "status": status}
        for field in ("supporting_evidence_ids", "counter_evidence_ids"):
            candidates, truncated, valid = bounded_evidence_refs(value.get(field), MAX_EVIDENCE_REFS)
            parsed = [reference_uuid(item) for item in candidates]
            hypothesis[field] = list(dict.fromkeys(str(item) for item in parsed if item in scoped_ids))
            incomplete |= truncated or not valid or any(item not in scoped_ids for item in parsed)
        hypotheses[cause] = hypothesis
    return list(hypotheses.values()), incomplete


async def read_investigation(
    session: AsyncSession, tenant_id: str, incident_id: UUID, probe_limit: int,
    *, audit_actor: str | None = None,
) -> dict | None:
    if session.bind.dialect.name == "postgresql":
        # All bounded reads in one operator response see the same durable snapshot.
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    incident = await find_incident(session, tenant_id, incident_id)
    if incident is None:
        return None
    rows = (await session.scalars(select(HypothesisStep).where(
        HypothesisStep.incident_id == incident.id,
    ).order_by(HypothesisStep.step_no.desc()).limit(STEP_LIMIT + 1))).all()
    steps = []
    visible_rows = list(reversed(rows[:STEP_LIMIT]))
    remaining = MAX_EVIDENCE_REFS
    evidence_ids = set()
    for row in visible_rows:
        candidates, truncated, valid = bounded_evidence_refs(row.evidence_ids, remaining)
        remaining -= len(candidates)
        parsed = [reference_uuid(item) for item in candidates]
        refs = list(dict.fromkeys(item for item in parsed if item is not None))
        evidence_ids.update(refs)
        scores = row.cause_scores if isinstance(row.cause_scores, dict) else {}
        steps.append({
            "step_no": row.step_no, "decision": row.decision, "probe_id": row.probe_id,
            "hypotheses": [name for name in LAB_CAUSES if name in scores],
            "evidence_ids": refs, "incomplete_evidence": truncated or not valid or None in parsed,
        })
    evidence = {}
    evidence_rows = []
    if evidence_ids:
        evidence_rows = (await session.scalars(select(Evidence).where(
            Evidence.incident_id == incident.id, Evidence.tenant_id == tenant_id,
            Evidence.id.in_(evidence_ids),
        ))).all()
        evidence = {
            row.id: {"id": str(row.id), "source": row.source, "validity": row.validity,
                     **evidence_display(row)}
            for row in evidence_rows
        }
    for row, step in zip(visible_rows, steps, strict=True):
        refs = step.pop("evidence_ids")
        scoped = {item: evidence[item] for item in refs if item in evidence}
        step["evidence"] = list(scoped.values())
        step["competing_hypotheses"], incomplete = project_hypotheses(row.competing_hypotheses, set(scoped))
        step["incomplete_evidence"] |= incomplete or len(scoped) != len(refs)

    assessment = (await session.execute(select(
        DecisionAssessment.reason, DecisionAssessment.outcome, DecisionAssessment.step_no,
    ).where(DecisionAssessment.incident_id == incident.id, DecisionAssessment.tenant_id == tenant_id)
        .order_by(DecisionAssessment.step_no.desc()).limit(1))).one_or_none()
    advisory = (await session.execute(select(ModelAdvisory.state, ModelAdvisory.reason_code).where(
        ModelAdvisory.incident_id == incident.id, ModelAdvisory.tenant_id == tenant_id,
        ModelAdvisory.state.in_(ADVISORY_FALLBACK_REASONS),
    ))).one_or_none()
    fallback = None
    if advisory is not None:
        fallback = advisory.reason_code if advisory.reason_code in ADVISORY_FALLBACK_REASONS[advisory.state] else "UNKNOWN"
    latest_effect = await session.scalar(select(EffectReceipt.state).where(
        EffectReceipt.incident_id == incident.id, EffectReceipt.tenant_id == tenant_id,
    ).order_by(EffectReceipt.created_at.desc(), EffectReceipt.id.desc()).limit(1))
    recovery = await recorded_recovery_timing(session, tenant_id, incident.id, include_outcome_source=True)
    handoff_reason = incident.operator_handoff_reason
    handoff = None
    if incident.status_projection == "NEEDS_REVIEW" and handoff_reason in DEFAULT_HANDOFF_STEPS:
        handoff = {"reason_code": handoff_reason, "next_steps": DEFAULT_HANDOFF_STEPS[handoff_reason]}
    report = {
        "incident": IncidentView.model_validate(incident),
        "probe_budget": {"used": incident.probe_used, "limit": probe_limit,
                         "remaining": max(0, probe_limit - incident.probe_used)},
        "steps": steps,
        "steps_truncated": len(rows) > STEP_LIMIT,
        "latest_assessment": dict(assessment._mapping) if assessment else None,
        "operator_handoff": handoff,
        "advisory_fallback_reason": fallback,
        "latest_effect_state": latest_effect,
        "recovery": recovery,
    }
    if audit_actor is not None and evidence_rows:
        accessed = [(row.id, row.classification) for row in evidence_rows]
        # End the read-only projection snapshot before persisting the access event.
        await session.rollback()
        await record_evidence_access(session, tenant_id, incident_id, audit_actor, "INVESTIGATION", accessed)
    return report
