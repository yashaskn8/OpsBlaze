"""Run in a separate process from API and outbox dispatcher."""

import asyncio
import logging
import signal
from contextlib import suppress
from datetime import timedelta

from temporalio.exceptions import ApplicationError, CancelledError
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
    Worker,
)

from backend.settings import get_settings
from backend.telemetry import initialize_tracing
from backend.temporal_connection import connect_temporal
from backend.workers.heartbeat import heartbeat_loop
from backend.workflows.activities import (
    apply_approved_simulator_plan,
    inspect_incident_read_only,
    project_incident_status,
    run_manual_investigation,
    select_incident_route,
)
from backend.workflows.incident import IncidentWorkflow, ManualInvestigationWorkflow


class _RedactedActivity(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput):
        try:
            return await super().execute_activity(input)
        except CancelledError:
            raise CancelledError("OpsBlaze activity cancelled") from None
        except ApplicationError as exc:
            raise ApplicationError(
                "OpsBlaze execution failed", type="OpsBlazeActivityFailure",
                non_retryable=exc.non_retryable, next_retry_delay=exc.next_retry_delay,
            ) from None
        except Exception:
            # Temporal copies failure messages and exception causes to logs and history.
            raise ApplicationError("OpsBlaze execution failed", type="OpsBlazeActivityFailure") from None


class RedactActivityFailures(Interceptor):
    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _RedactedActivity(next)


async def main() -> None:
    settings = get_settings()
    initialize_tracing(settings)
    client = await connect_temporal(settings)
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[IncidentWorkflow, ManualInvestigationWorkflow],
        activities=[inspect_incident_read_only, project_incident_status, apply_approved_simulator_plan,
                    select_incident_route, run_manual_investigation],
        interceptors=[RedactActivityFailures()],
        max_concurrent_workflow_tasks=settings.worker_workflow_slots,
        max_concurrent_activities=settings.worker_activity_slots,
        max_concurrent_workflow_task_polls=settings.worker_workflow_polls,
        max_concurrent_activity_task_polls=settings.worker_activity_polls,
        graceful_shutdown_timeout=timedelta(seconds=5),
    )
    loop = asyncio.get_running_loop()
    shutdown_task: asyncio.Task[None] | None = None

    def _request_graceful_shutdown() -> None:
        nonlocal shutdown_task
        if shutdown_task is None:
            shutdown_task = asyncio.create_task(worker.shutdown())

    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, _request_graceful_shutdown)

    heartbeat = asyncio.create_task(heartbeat_loop("incident_worker"))
    try:
        await worker.run()
    finally:
        if shutdown_task is not None:
            with suppress(asyncio.CancelledError):
                await shutdown_task
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from backend.database import run_worker
    asyncio.run(run_worker(main))
