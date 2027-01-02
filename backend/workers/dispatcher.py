"""Claim pending intents in short PostgreSQL transactions, then dispatch outside DB."""

import asyncio
import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from backend.database import get_session_maker
from backend.settings import get_settings
from backend.telemetry import (
    initialize_metrics,
    initialize_tracing,
    record_outbox_delivered,
    trace_operation,
)
from backend.temporal_connection import connect_temporal
from backend.trace_refs import admission_parent
from backend.workers.heartbeat import heartbeat_loop
from backend.workers.lineage_recovery import lineage_recovery_loop
from backend.workers.outbox import (
    Claim,
    acknowledge_claim,
    acknowledge_claims,
    claim_intent,
    claim_intent_batch,
)

_DEFAULT_ACK_CLAIM = acknowledge_claim
_DEFAULT_ACK_CLAIMS = acknowledge_claims
from backend.workers.outbox_timing import (
    MAX_BATCH_SIZE,
    TEMPORAL_ITEM_TIMEOUT_SECONDS,
)
from backend.workflows.incident import IncidentWorkflow, ManualInvestigationWorkflow

log = logging.getLogger(__name__)
DELIVERY_TIMEOUT_SECONDS = 5
MAX_CONCURRENT_DISPATCHES = 8


def workflow_id(tenant_id: str, incident_id: UUID) -> str:
    return f"opsblaze/{tenant_id}/{incident_id}"


async def deliver_intent(client: Client, intent: tuple[int, str, str, str, dict | None]) -> None:
    _, tenant_id, incident_id, kind, payload = intent[:5]
    wid = workflow_id(tenant_id, UUID(incident_id))
    if kind in {"START_WORKFLOW", "MANUAL_INVESTIGATE"}:
        run = IncidentWorkflow.run
        args: list[str | int] = [tenant_id, incident_id]
        if kind == "MANUAL_INVESTIGATE":
            run = ManualInvestigationWorkflow.run
            args.append(intent[0])
            wid = f"{wid}/manual/{intent[0]}"
        try:
            await client.start_workflow(
                run,
                args=args,
                id=wid,
                task_queue=get_settings().temporal_task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except WorkflowAlreadyStartedError:
            # Covers an acknowledgment lost after a successful Temporal start.
            pass
    elif kind == "CANCEL_WORKFLOW":
        handle = client.get_workflow_handle(wid)
        try:
            await handle.signal(IncidentWorkflow.request_cancel)
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
            # Projection may have already resolved the durable cancellation
            # before the signal was delivered (or its acknowledgement was lost).
            # Acknowledge only the exact completed workflow run, never a
            # missing workflow, an unrelated terminal result, or a successor.
            execution = await handle.describe()
            if (
                execution.id != wid
                or execution.workflow_type != "IncidentWorkflow"
                or execution.status != WorkflowExecutionStatus.COMPLETED
                or not isinstance(execution.run_id, str)
                or not execution.run_id
                or await client.get_workflow_handle(wid, run_id=execution.run_id).result(
                    follow_runs=False,
                ) != "CANCELLED"
            ):
                raise
    elif kind == "ACKNOWLEDGE_REVIEW":
        await client.get_workflow_handle(wid).signal(
            IncidentWorkflow.acknowledge_review
        )
    elif kind == "OPERATOR_HANDOFF":
        handle = client.get_workflow_handle(wid)
        try:
            await handle.signal(IncidentWorkflow.acknowledge_review)
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
            # A concurrent abstention or lost signal acknowledgement can leave a closed workflow.
            execution = await handle.describe()
            if (
                execution.id != wid
                or execution.workflow_type != "IncidentWorkflow"
                or execution.status != WorkflowExecutionStatus.COMPLETED
                or await client.get_workflow_handle(wid, run_id=execution.run_id).result() != "NEEDS_REVIEW"
            ):
                raise
    elif kind == "PLAN_DECIDED":
        if (
            not isinstance(payload, dict)
            or set(payload) != {"plan_id", "approved"}
            or not isinstance(payload.get("plan_id"), str)
            or type(payload.get("approved")) is not bool
        ):
            raise ValueError("plan signal must have a canonical typed payload")
        try:
            plan_id = UUID(payload["plan_id"])
        except ValueError as exc:
            raise ValueError("plan signal has an invalid plan ID") from exc
        if str(plan_id) != payload["plan_id"]:
            raise ValueError("plan signal ID is not canonical")
        await client.get_workflow_handle(wid).signal(
            IncidentWorkflow.plan_decided,
            args=[str(plan_id), payload["approved"]],
        )
    else:
        raise ValueError("unsupported outbox kind")


async def _deliver_and_ack_inner(
    client: Client, sessions: async_sessionmaker[AsyncSession], intent: Claim,
) -> None:
    entry_id = intent[0]
    try:
        incident_id = UUID(intent[2])
        parent = await admission_parent(
            sessions, intent[1], incident_id,
            enabled=bool(get_settings().otel_traces_endpoint),
        )
        with trace_operation(
            "opsblaze.outbox.deliver", incident_id=incident_id,
            event_id=entry_id, parent=parent,
        ):
            async with asyncio.timeout(DELIVERY_TIMEOUT_SECONDS):
                await deliver_intent(client, intent)
        record_outbox_delivered(intent[3], "ok")
    except Exception as exc:
        record_outbox_delivered(intent[3], "deferred")
        # Temporal exception text may include sensitive payloads. Persist a
        # safe class label only; never log the exception or traceback.
        log.warning(
            "Temporal outbox delivery deferred: intent_id=%s class=%s",
            entry_id, type(exc).__name__,
        )
        # Preserve the leased intent for durable retry; no false ACK.
        return
    try:
        await acknowledge_claim(sessions, intent)
    except Exception as exc:
        # Temporal may have committed while PostgreSQL was unavailable.
        # Preserve the row for stable-ID retry; do not reissue an effect.
        log.warning(
            "Temporal outbox acknowledgment deferred: intent_id=%s class=%s",
            entry_id, type(exc).__name__,
        )


async def _deliver_and_ack(
    client: Client, sessions: async_sessionmaker[AsyncSession], intent: Claim,
) -> None:
    # Bound the whole item, including trace lookup and ACK. A timeout does
    # not prove the remote operation failed; leave it eligible for retry.
    try:
        async with asyncio.timeout(TEMPORAL_ITEM_TIMEOUT_SECONDS):
            await _deliver_and_ack_inner(client, sessions, intent)
    except TimeoutError:
        log.warning("Temporal outbox item deadline exceeded: intent_id=%s", intent[0])


async def dispatch_once(
    client: Client, sessions: async_sessionmaker[AsyncSession],
    *, tenant_filter: str | None = None, incident_filter: UUID | None = None,
) -> bool:
    try:
        intent = await claim_intent(sessions, tenant_filter=tenant_filter, incident_filter=incident_filter)
    except Exception as exc:
        # PostgreSQL may be temporarily unreachable. A claim failure must
        # not terminate the dispatcher or invent a successful delivery.
        log.warning(
            "Temporal outbox claim deferred: class=%s",
            type(exc).__name__,
        )
        return False
    if intent is None:
        return False
    await _deliver_and_ack(client, sessions, intent)
    return True


async def dispatch_batch(
    client: Client, sessions: async_sessionmaker[AsyncSession],
    *, tenant_filter: str | None = None, limit: int = 10,
    concurrency: int | None = None,
) -> int:
    try:
        intents = await claim_intent_batch(
            sessions, tenant_filter=tenant_filter, limit=limit,
        )
    except Exception as exc:
        log.warning(
            "Temporal outbox batch claim deferred: class=%s",
            type(exc).__name__,
        )
        return 0
    if intents:
        bound = max(1, min(32, concurrency or get_settings().dispatcher_concurrency))
        sem = asyncio.Semaphore(bound)
        batch_ack = (
            acknowledge_claim is _DEFAULT_ACK_CLAIM
            and acknowledge_claims is _DEFAULT_ACK_CLAIMS
        )

        if not batch_ack:
            async def _bounded_deliver(intent: Claim) -> None:
                async with sem:
                    await _deliver_and_ack(client, sessions, intent)

            # A locally cancelled item remains leased for retry. Structured
            # concurrency drains the rest of the claimed batch before the
            # caller returns; cancelling the caller still cancels/joins all.
            async with asyncio.TaskGroup() as tasks:
                for intent in intents:
                    tasks.create_task(_bounded_deliver(intent))
        else:
            delivered: list[Claim] = []

            async def _deliver_only(intent: Claim) -> None:
                async with sem:
                    entry_id = intent[0]
                    try:
                        async with asyncio.timeout(TEMPORAL_ITEM_TIMEOUT_SECONDS):
                            incident_id = UUID(intent[2])
                            parent = await admission_parent(
                                sessions, intent[1], incident_id,
                                enabled=bool(get_settings().otel_traces_endpoint),
                            )
                            with trace_operation(
                                "opsblaze.outbox.deliver", incident_id=incident_id,
                                event_id=entry_id, parent=parent,
                            ):
                                async with asyncio.timeout(DELIVERY_TIMEOUT_SECONDS):
                                    await deliver_intent(client, intent)
                            record_outbox_delivered(intent[3], "ok")
                            delivered.append(intent)
                    except TimeoutError:
                        record_outbox_delivered(intent[3], "deferred")
                        log.warning("Temporal outbox item deadline exceeded: intent_id=%s", entry_id)
                    except Exception as exc:
                        record_outbox_delivered(intent[3], "deferred")
                        log.warning(
                            "Temporal outbox delivery deferred: intent_id=%s class=%s",
                            entry_id, type(exc).__name__,
                        )

            # An independently cancelled RPC is not a batch-wide shutdown:
            # retain that lease, join surviving deliveries, acknowledge only
            # those that actually completed. Never let sibling work escape
            # the batch/worker lifetime.
            async with asyncio.TaskGroup() as tasks:
                for intent in intents:
                    tasks.create_task(_deliver_only(intent))
            if delivered:
                try:
                    async with asyncio.timeout(TEMPORAL_ITEM_TIMEOUT_SECONDS):
                        await acknowledge_claims(sessions, delivered)
                except Exception as exc:
                    log.warning(
                        "Temporal outbox batch acknowledgment deferred: count=%s class=%s",
                        len(delivered), type(exc).__name__,
                    )
    return len(intents)


async def main() -> None:
    settings = get_settings()
    initialize_tracing(settings)
    initialize_metrics(settings)
    client = await connect_temporal(settings)
    sessions = get_session_maker()
    log.info("Outbox dispatcher started")
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(heartbeat_loop("dispatcher"))
        tasks.create_task(lineage_recovery_loop(sessions))
        idle_sleep = 0.005
        while True:
            claimed = await dispatch_batch(
                client, sessions, limit=MAX_BATCH_SIZE,
                concurrency=settings.dispatcher_concurrency,
            )
            if claimed == 0:
                await asyncio.sleep(idle_sleep)
                idle_sleep = min(0.05, idle_sleep * 2)
            else:
                idle_sleep = 0.005


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from backend.database import run_worker
    asyncio.run(run_worker(main))
