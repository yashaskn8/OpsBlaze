from datetime import UTC, datetime
from uuid import UUID

from opentelemetry.context import Context
from sqlalchemy import case, select, update
from temporalio import activity

from backend.database import get_session_maker
from backend.events import notify_ui_event
from backend.lifecycle import TERMINAL_STATES
from backend.models import Incident, UIEvent
from backend.settings import get_settings
from backend.telemetry import trace_operation
from backend.trace_refs import admission_parent
from backend.workflows.activity_timing import schedule_to_start_ms


def _trace_activity(operation: str, incident_id: str, parent: Context | None = None):
    delay = None
    if activity.in_activity():
        info = activity.info()
        delay = schedule_to_start_ms(
            info.current_attempt_scheduled_time, info.started_time,
        )
    return trace_operation(
        operation, incident_id=UUID(incident_id), activity_schedule_to_start_ms=delay, parent=parent,
    )


async def _activity_parent(tenant_id: str, incident_id: str) -> Context:
    if not get_settings().otel_traces_endpoint:
        return Context()
    return await admission_parent(
        get_session_maker(), tenant_id, UUID(incident_id), enabled=True,
    )


# A projection is only a cached view of Temporal history. These state guards
# block stale activity retries and impossible terminal transitions.
PREDECESSORS: dict[str, tuple[str, ...]] = {
    "INVESTIGATING": ("DISPATCH_PENDING",),
    "AWAITING_APPROVAL": ("INVESTIGATING",),
    "EXECUTING": ("PLAN_DECIDED",),
    "VERIFIED": ("EXECUTING",),
    "FAILED": ("EXECUTING",),
    "NEEDS_REVIEW": (
        "INVESTIGATING", "PLAN_DECIDED", "EXECUTING", "REVIEW_ACKNOWLEDGED",
    ),
    "CANCELLED": (
        "DISPATCH_PENDING", "INVESTIGATING", "AWAITING_APPROVAL",
        "CANCEL_REQUESTED", "REVIEW_ACKNOWLEDGED",
    ),
}

# A committed cancellation precedes these requested projections. Resolve it
# in the same guarded write, not by waiting for an outbox signal or trusting
# a stale workflow-local flag. Never override a durable effect checkpoint.
CANCEL_AWARE_PROJECTIONS = frozenset({
    "INVESTIGATING", "AWAITING_APPROVAL", "EXECUTING", "NEEDS_REVIEW",
})


@activity.defn(name="project_incident_status")
async def project_incident_status(
    tenant_id: str, incident_id: str, state: str,
) -> str | None:
    try:
        predecessors = PREDECESSORS[state]
    except KeyError as exc:
        raise ValueError("unsupported workflow projection") from exc

    cancel_aware = state in CANCEL_AWARE_PROJECTIONS
    if cancel_aware:
        predecessors = (*predecessors, "CANCEL_REQUESTED")
    projected_state = (
        case((Incident.status_projection == "CANCEL_REQUESTED", "CANCELLED"), else_=state)
        if cancel_aware else state
    )
    parent = await _activity_parent(tenant_id, incident_id)
    with _trace_activity("opsblaze.incident.project", incident_id, parent):
        async with get_session_maker()() as session, session.begin():
            source_id = UUID(incident_id)
            projected = (await session.execute(
                update(Incident)
                .where(
                    Incident.id == source_id,
                    Incident.tenant_id == tenant_id,
                    Incident.status_projection.in_(predecessors),
                )
                .values(
                    status_projection=projected_state,
                    status_version=Incident.status_version + 1,
                    phase_entered_at=datetime.now(UTC),
                )
                .returning(Incident.status_projection, Incident.status_version)
            )).one_or_none()
            if projected is not None:
                actual_state, new_version = projected
                session.add(UIEvent(
                    tenant_id=tenant_id, incident_id=source_id,
                    kind=actual_state, projection_version=new_version,
                ))
                await notify_ui_event(session, tenant_id, source_id)
                if cancel_aware and actual_state == "CANCELLED":
                    return "CANCELLED"
            else:
                # A rejected transition is not a successful projection.
                # A scoped terminal row is conclusive, including a prior
                # committed attempt whose Temporal acknowledgement was lost.
                # Never allow a stale workflow to overwrite that terminal row.
                current = await session.scalar(select(Incident.status_projection).where(
                    Incident.id == source_id, Incident.tenant_id == tenant_id,
                ))
                if current in TERMINAL_STATES:
                    return current
                if current is None or current == state:
                    return None
                if state == "AWAITING_APPROVAL" and current in {
                    "PLAN_DECIDED", "REVIEW_ACKNOWLEDGED",
                }:
                    # A version-fenced operator decision can legitimately win
                    # between the original projection and its activity retry.
                    # The workflow still needs to consume its durable signal.
                    return None
                # No durable terminal state was established. Keep the
                # incumbent projection unchanged for reconciliation; do not
                # claim completion, start a probe or schedule an effect.
                return "PROJECTION_CONFLICT"
            # Keep the historical null output for ordinary projections.
            return None


@activity.defn(name="inspect_incident_read_only")
async def inspect_incident_read_only(
    tenant_id: str, incident_id: str
) -> str:
    from backend.investigator.advisory import MAX_RESERVE_TOKENS
    from backend.investigator.advisory_protocol import STRUCTURED_V1, TOOLS_V2
    from backend.investigator.baseline import inspect
    from backend.routing.decision import (
        PINNED_ROUTE_VERSIONS,
        ROUTER_POLICY_ID,
        pinned_runbook_strategy,
        read_route,
    )

    parent = await _activity_parent(tenant_id, incident_id)
    with _trace_activity("opsblaze.incident.inspect", incident_id, parent):
        sessions = get_session_maker()
        source_id = UUID(incident_id)
        async with sessions() as session:
            incident = await session.get(Incident, source_id)
            if incident is not None and incident.tenant_id == tenant_id and (incident.created_by or "").startswith("a2a:"):
                from backend.a2a_tasks import run_admitted_investigation

                return await run_admitted_investigation(sessions, session, incident)
            decision = await read_route(session, tenant_id, source_id)
        model_id = None
        revision = STRUCTURED_V1
        reuse_legacy_advice = False
        strategy = "ADAPTIVE"
        target_kind = "simulator"
        if decision is not None:
            features = decision.context_features if isinstance(decision.context_features, dict) else {}
            target_kind = str(features.get("target_kind") or "simulator")
            max_cap = get_settings().max_probe_calls_per_incident
            cap_valid = (
                1 <= decision.cost_cap_probes <= max_cap
                if target_kind == "operational"
                else decision.cost_cap_probes == 2
            )
            if decision.policy_id != ROUTER_POLICY_ID or not cap_valid:
                return "ABSTAINED"
            if decision.route == "AGENT_NO_MEMORY":
                if (
                    decision.router_version not in PINNED_ROUTE_VERSIONS or not decision.model_id
                    or decision.model_token_reservation != MAX_RESERVE_TOKENS
                ):
                    return "ABSTAINED"
                model_id = decision.model_id
                revision = features.get("advisory_protocol", STRUCTURED_V1)
                if revision not in (STRUCTURED_V1, TOOLS_V2):
                    return "ABSTAINED"
            elif decision.route == "RUNBOOK":
                reuse_legacy_advice = decision.router_version is None
                strategy = pinned_runbook_strategy(decision)
            else:
                return "ABSTAINED"
        allow_memory = decision is None or decision.route != "AGENT_NO_MEMORY"
        if target_kind == "operational":
            from backend.investigator.runtime_causal import inspect_operational_incident

            op_strategy = "FIXED_RUNBOOK" if strategy == "FIXED_RUNBOOK" else "CAUSAL_OPERATIONAL"
            return await inspect_operational_incident(
                sessions, tenant_id, source_id,
                strategy=op_strategy,
                allow_memory=allow_memory,
            )
        if (decision is not None and decision.route == "RUNBOOK" and not reuse_legacy_advice
                and activity.in_activity() and activity.info().attempt > 1):
            # A retry can follow loss of a successful activity completion. Recover
            # a verified durable result before re-entering the investigation.
            from backend.plan_evidence import resume_committed_inspection

            async with sessions() as session:
                retained = await resume_committed_inspection(session, tenant_id, source_id)
            if retained is not None:
                return retained
        preloaded_lessons = None
        if (
            allow_memory
            and decision is not None
            and isinstance(decision.context_features, dict)
            and decision.context_features.get("memory_status") == "NO_MEMORY"
            and decision.context_features.get("eligible_lesson_ids") == []
        ):
            preloaded_lessons = ([], "NO_MEMORY")
        return await inspect(
            sessions, tenant_id, source_id, advisory_model=model_id,
            advisory_revision=revision,
            reuse_legacy_advice=reuse_legacy_advice,
            allow_memory=allow_memory,
            strategy=strategy,
            preloaded_lessons=preloaded_lessons,
        )


@activity.defn(name="apply_approved_simulator_plan")
async def apply_approved_simulator_plan(
    tenant_id: str, incident_id: str, plan_id: str,
) -> str:
    from backend.plans import execute_approved_simulator_plan

    parent = await _activity_parent(tenant_id, incident_id)
    with _trace_activity("opsblaze.incident.simulator_apply", incident_id, parent):
        return await execute_approved_simulator_plan(
            get_session_maker(), tenant_id, UUID(incident_id), UUID(plan_id)
        )


@activity.defn(name="select_incident_route")
async def select_incident_route(tenant_id: str, incident_id: str) -> str:
    from backend.routing.decision import select_route

    parent = await _activity_parent(tenant_id, incident_id)
    with _trace_activity("opsblaze.incident.route", incident_id, parent):
        decision = await select_route(get_session_maker(), tenant_id, UUID(incident_id))
        return decision.route if decision is not None else "HANDOFF"


@activity.defn
async def run_manual_investigation(tenant_id: str, incident_id: str, intent_id: int) -> str:
    from sqlalchemy import select

    from backend.investigator.baseline import write_step
    from backend.models import OutboxEntry, RevokedIdentity
    from backend.probes.gateway import ProbeDenied, invoke_probe

    incident_uuid = UUID(incident_id)
    sessions = get_session_maker()
    async with sessions() as session:
        row = (await session.execute(select(OutboxEntry.payload, Incident.status_version)
            .join(Incident, Incident.id == OutboxEntry.incident_id)
            .where(Incident.tenant_id == tenant_id, Incident.id == incident_uuid,
                   OutboxEntry.id == intent_id, OutboxEntry.kind == "MANUAL_INVESTIGATE",
                   OutboxEntry.dead_lettered_at.is_(None)))).one_or_none()
        if row is None or not isinstance(row.payload, dict):
            return "DENIED"
        actor, version, step_no = (row.payload.get(key) for key in ("requested_by", "status_version", "step_no"))
        if type(version) is not int or version != row.status_version or step_no is None:
            return "SUPERSEDED"
        if type(step_no) is not int or step_no < 1 or not isinstance(actor, str) or not 1 <= len(actor) <= 48:
            return "DENIED"
        if await session.get(RevokedIdentity, (tenant_id, actor)) is not None:
            return "DENIED"

    try:
        probe = await invoke_probe(
            sessions, tenant_id, incident_uuid, step_no, "simulator.health", expected_status_version=version,
        )
    except ProbeDenied:
        return "DENIED"
    evidence = [str(probe.evidence_id)] if probe.evidence_id else []
    result, decision = {
        "OK": ("OBSERVED", "MANUAL_OBSERVATION_RECORDED"),
        "UNAVAILABLE": ("UNAVAILABLE", "MANUAL_OBSERVATION_UNAVAILABLE"),
        "DENIED": ("DENIED", "MANUAL_OBSERVATION_DENIED"),
    }[probe.outcome]
    await write_step(sessions, incident_uuid, step_no, evidence, decision, {}, "simulator.health")
    return result
