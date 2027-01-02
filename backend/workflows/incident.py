from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

from backend.lifecycle import TERMINAL_STATES

# Activities run outside replay and do all database / external I/O.
ACTIVITY_TIMEOUT = timedelta(seconds=15)
RETRIES = RetryPolicy(maximum_attempts=3)
STOP_PROJECTION_RECEIPTS = (*TERMINAL_STATES, "PROJECTION_CONFLICT")


@workflow.defn
class IncidentWorkflow:
    def __init__(self) -> None:
        self.cancel_requested = False
        self.review_acknowledged = False
        self.plan_decision: tuple[str, bool] | None = None

    @workflow.signal
    def request_cancel(self) -> None:
        self.cancel_requested = True

    @workflow.signal
    def acknowledge_review(self) -> None:
        self.review_acknowledged = True

    @workflow.signal
    def plan_decided(self, plan_id: str, approved: bool) -> None:
        # Temporal signals can be redelivered after an outbox lost ACK.
        # The first recorded version-bound human decision wins; conflicting
        # later signals cannot upgrade a rejection or replace a plan ID.
        if self.plan_decision is None:
            self.plan_decision = (plan_id, approved)

    @workflow.run
    async def run(self, tenant_id: str, incident_id: str) -> str:
        async def project(state: str) -> str | None:
            return await workflow.execute_activity(
                "project_incident_status",
                args=[tenant_id, incident_id, state],
                start_to_close_timeout=ACTIVITY_TIMEOUT,
                retry_policy=RETRIES,
            )

        async def finish(state: str) -> str:
            # Legacy history contains null activity results. New explicit
            # receipts identify a durable terminal state or a conflict before
            # anything further is scheduled. A conflict is not a completed
            # incident projection and remains eligible for reconciliation.
            receipt = await project(state)
            return receipt if receipt in STOP_PROJECTION_RECEIPTS else state

        if self.cancel_requested:
            return await finish("CANCELLED")

        if (receipt := await project("INVESTIGATING")) in STOP_PROJECTION_RECEIPTS:
            return receipt
        route = await workflow.execute_activity(
            "select_incident_route",
            args=[tenant_id, incident_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRIES,
        )
        if route not in ("RUNBOOK", "AGENT_NO_MEMORY"):
            return await finish("NEEDS_REVIEW")
        probe_result = await workflow.execute_activity(
            "inspect_incident_read_only",
            args=[tenant_id, incident_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRIES,
        )
        if self.cancel_requested:
            return await finish("CANCELLED")
        if probe_result != "SIMULATOR_REVIEW_REQUIRED":
            return await finish("NEEDS_REVIEW")

        # No unsupported production effect is performed by this baseline worker.
        if (receipt := await project("AWAITING_APPROVAL")) in STOP_PROJECTION_RECEIPTS:
            return receipt
        await workflow.wait_condition(
            lambda: self.cancel_requested or self.review_acknowledged or self.plan_decision is not None
        )
        if self.cancel_requested:
            return await finish("CANCELLED")
        if self.plan_decision is not None:
            plan_id, approved = self.plan_decision
            if not approved:
                return await finish("NEEDS_REVIEW")
            if (receipt := await project("EXECUTING")) in STOP_PROJECTION_RECEIPTS:
                return receipt
            result = await workflow.execute_activity(
                "apply_approved_simulator_plan",
                args=[tenant_id, incident_id, plan_id],
                start_to_close_timeout=ACTIVITY_TIMEOUT,
                retry_policy=RETRIES,
            )
            final_state = "VERIFIED" if result == "VERIFIED" else "NEEDS_REVIEW"
            return await finish(final_state)
        return await finish("NEEDS_REVIEW")


@workflow.defn
class ManualInvestigationWorkflow:
    """One version-fenced observation with no proposal or effect authority."""

    @workflow.run
    async def run(self, tenant_id: str, incident_id: str, intent_id: int) -> str:
        return await workflow.execute_activity(
            "run_manual_investigation", args=[tenant_id, incident_id, intent_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT, retry_policy=RETRIES,
        )
