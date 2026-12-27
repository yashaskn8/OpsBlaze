"""Drive the lab comparison through registered Temporal activities and the outbox."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import bindparam, select
from temporalio.client import Client

from backend.database import get_session_maker
from backend.evaluation.local_benchmarks import Strategy, run_e5_paired_recovery_cost
from backend.models import Incident, IncidentPlan, OutboxEntry
from backend.routing.decision import select_route
from backend.workers.dispatcher import dispatch_once, workflow_id


async def run_e5_with_temporal(
    client: Client, tenant_prefix: str,
    *, review_requested: Callable[[str, UUID, int], Awaitable[None]],
) -> dict:
    """Notify a separate reviewer and await their normal version-bound API decision."""
    sessions = get_session_maker()

    async def drive(tenant: str, incident_id: UUID, strategy: Strategy) -> None:
        await select_route(
            sessions, tenant, incident_id,
            strategy_mode="FIXED_RUNBOOK" if strategy == "FIXED_RUNBOOK" else "DEFAULT",
        )
        handle = client.get_workflow_handle(workflow_id(tenant, incident_id))
        notified = False
        # Reading eligibility with the projection avoids opening a claim transaction
        # after an ACK or during an existing lease. The actual fenced claim still
        # rechecks eligibility/ordering and is restricted to this trial and tenant.
        due = select(OutboxEntry.id).where(
            OutboxEntry.incident_id == Incident.id,
            OutboxEntry.kind != "PROJECT_EXPERIENCE",
            OutboxEntry.delivered_at.is_(None), OutboxEntry.dead_lettered_at.is_(None),
            OutboxEntry.available_at <= bindparam("now"),
        ).exists()
        projection = (
            select(Incident.status_projection, IncidentPlan.id, IncidentPlan.version, due)
            .outerjoin(IncidentPlan, (IncidentPlan.incident_id == Incident.id)
                       & (IncidentPlan.tenant_id == Incident.tenant_id))
            .where(Incident.tenant_id == tenant, Incident.id == incident_id)
        )
        deadline = asyncio.timeout(30)
        stage, status, polls, dispatches = "read_projection", None, 0, 0
        try:
            async with deadline:
                while True:
                    stage = "read_projection"
                    async with sessions() as session:
                        status, plan_id, plan_version, has_due = (await session.execute(
                            projection, {"now": datetime.now(UTC)},
                        )).one()
                    polls += 1
                    if status in {"NEEDS_REVIEW", "VERIFIED", "CANCELLED", "FAILED"}:
                        stage = "workflow_result"
                        await handle.result()
                        return
                    if status == "AWAITING_APPROVAL" and plan_id is not None and not notified:
                        notified = True
                        stage = "review"
                        await review_requested(tenant, plan_id, plan_version)
                        continue
                    if has_due:
                        stage = "dispatch"
                        dispatches += 1
                        await dispatch_once(client, sessions, tenant_filter=tenant, incident_filter=incident_id)
                    stage = "wait_for_progress"
                    await asyncio.sleep(0.05)
        except TimeoutError as exc:
            if not deadline.expired():
                raise  # Do not misclassify a shorter timeout raised by a dependency.
            last = status if status in {
                "DISPATCH_PENDING", "INVESTIGATING", "AWAITING_APPROVAL", "PLAN_DECIDED",
                "EXECUTING", "CANCEL_REQUESTED", "REVIEW_ACKNOWLEDGED",
                "NEEDS_REVIEW", "VERIFIED", "CANCELLED", "FAILED",
            } else "unknown"
            raise TimeoutError(
                f"E5 trial deadline: stage={stage}, last_projection={last}, "
                f"polls={polls}, dispatch_calls={dispatches}, reviewer_notified={notified}"
            ) from exc

    return await run_e5_paired_recovery_cost(sessions, tenant_prefix, drive_trial=drive)
