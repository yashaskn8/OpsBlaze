"""Read-only validation shared by recovery, review and simulator execution boundaries."""
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import (
    DecisionAssessment,
    Evidence,
    HypothesisStep,
    Incident,
    IncidentPlan,
    PolicyAssignment,
    ProbeCall,
    RevokedIdentity,
    SimulatorTarget,
)
from backend.plan_proposals import digest_plan
from backend.policy.constants import INCUMBENT_POLICY_ID
from backend.probes.gateway import classify_evidence_freshness, evidence_links_intact
from backend.settings import get_settings


async def current_plan_evidence_is_intact(
    session: AsyncSession, plan: IncidentPlan,
) -> bool:
    """Recheck durable evidence and assessment before approval and first effect."""
    ids = plan.evidence_ids
    if (not isinstance(ids, list) or len(ids) != 2 or not all(isinstance(v, str) for v in ids)
            or ids[0] == ids[1]):
        return False
    try:
        refs = [UUID(value) for value in ids]
    except (ValueError, TypeError, AttributeError):
        return False
    if not await evidence_links_intact(session, plan.incident_id, refs):
        return False
    # A denied tool call after the original assessment invalidates permission
    # to act; a stale positive assessment cannot hide it.
    denied = await session.scalar(
        select(ProbeCall.id).where(
            ProbeCall.incident_id == plan.incident_id,
            ProbeCall.outcome == "DENIED",
        ).limit(1)
    )
    if denied is not None:
        return False

    expected_digest = digest_plan(
        plan.tenant_id, plan.incident_id, plan.target_id,
        plan.expected_version, ids,
    )
    if plan.plan_digest != expected_digest:
        return False
    incident = await session.scalar(
        select(Incident).where(
            Incident.id == plan.incident_id,
            Incident.tenant_id == plan.tenant_id,
        )
    )
    if incident is None or incident.target_id != plan.target_id:
        return False
    if incident.created_by is not None and await session.get(
        RevokedIdentity, (plan.tenant_id, incident.created_by)
    ) is not None:
        return False
    evidence_snapshot = hashlib.sha256(
        json.dumps(ids, separators=(",", ":"), sort_keys=False).encode()
    ).hexdigest()
    assessment = await session.scalar(
        select(DecisionAssessment).where(
            DecisionAssessment.tenant_id == plan.tenant_id,
            DecisionAssessment.incident_id == plan.incident_id,
            DecisionAssessment.step_no == 2,
        )
    )
    if (
        assessment is None or assessment.outcome != "PROPOSED"
        or assessment.reason != "ACCEPTED"
        or assessment.evidence_digest != evidence_snapshot
    ):
        return False
    items = (await session.scalars(
        select(Evidence).where(
            Evidence.id.in_(refs),
            Evidence.tenant_id == plan.tenant_id,
            Evidence.incident_id == plan.incident_id,
        )
    )).all()
    if len(items) != 2:
        return False
    now = datetime.now(UTC)
    if (
        {row.source for row in items} != {"simulator.health", "simulator.version"}
        or any(
            classify_evidence_freshness(row, now=now) != "FRESH"
            or row.source_version != "simulator-v1"
            or row.classification != "INTERNAL"
            or row.target_id != plan.target_id
            or row.target_version != plan.expected_version
            or hashlib.sha256(row.redacted_excerpt.encode()).hexdigest() != row.sha256
            for row in items
        )
    ):
        return False
    target = await session.get(
        SimulatorTarget, (plan.tenant_id, plan.target_id)
    )
    if (
        target is None or target.version != plan.expected_version
        or target.healthy
    ):
        return False
    observed = {row.source: row.redacted_excerpt for row in items}
    # Check the exact typed observation, not only its self-reported hash.
    return (
        observed["simulator.health"] == '{"healthy":false}'
        and observed["simulator.version"]
            == json.dumps({"version": plan.expected_version}, separators=(",", ":"))
    )


async def resume_committed_inspection(
    session: AsyncSession, tenant: str, incident_id: UUID,
) -> str | None:
    """No receipt means resume normal work; an invalid existing receipt fails closed.

    Only the activity's read-only return value is recovered. The workflow still
    owns the next projection, and operator review and effect checks run independently.
    """
    row = (await session.execute(
        select(IncidentPlan, Incident, HypothesisStep, PolicyAssignment)
        .join(Incident, (Incident.id == IncidentPlan.incident_id)
              & (Incident.tenant_id == IncidentPlan.tenant_id))
        .outerjoin(HypothesisStep, (HypothesisStep.incident_id == Incident.id)
                   & (HypothesisStep.step_no == 2))
        .outerjoin(PolicyAssignment, (PolicyAssignment.incident_id == Incident.id)
                   & (PolicyAssignment.tenant_id == Incident.tenant_id))
        .where(IncidentPlan.tenant_id == tenant, IncidentPlan.incident_id == incident_id)
        # Match the ordinary assessment fence; never lock nullable outer-join rows.
        .with_for_update(of=Incident)
    )).one_or_none()
    if row is None:
        return None
    plan, incident, step, pin = row
    if (incident.status_projection != "INVESTIGATING"
            or incident.probe_used > get_settings().max_probe_calls_per_incident
            or plan.status != "PROPOSED" or plan.version != 1
            or plan.action_id != "SIMULATOR_MARK_HEALTHY"
            or pin is None or pin.policy_id != INCUMBENT_POLICY_ID
            or pin.bundle_id is not None or pin.rollout_id is not None
            or step is None or step.decision != "SIMULATOR_REVIEW_REQUIRED"
            or step.evidence_ids != plan.evidence_ids
            or not await current_plan_evidence_is_intact(session, plan)):
        return "ABSTAINED"
    return "SIMULATOR_REVIEW_REQUIRED"
