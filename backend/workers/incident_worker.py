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


async def _join_owned_task(task: asyncio.Task[None]) -> None:
    # A child may have been cancelled independently. Gather with exception
    # results distinguishes that from cancellation of this awaiting caller,
    # which must still propagate through gather.
    (failure,) = await asyncio.gather(task, return_exceptions=True)
    if isinstance(failure, BaseException) and not isinstance(failure, asyncio.CancelledError):
        raise failure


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
    accepting_shutdown = True

    def _request_graceful_shutdown() -> None:
        nonlocal shutdown_task
        if accepting_shutdown and shutdown_task is None:
            shutdown_task = asyncio.create_task(worker.shutdown())

    registered = []
    heartbeat: asyncio.Task[None] | None = None
    primary_failure: BaseException | None = None
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _request_graceful_shutdown)
            except (NotImplementedError, RuntimeError):
                continue
            registered.append(sig)

        heartbeat = asyncio.create_task(heartbeat_loop("incident_worker"))
        await worker.run()
    except BaseException as exc:
        primary_failure = exc
        raise
    finally:
        # Disarm our handlers before asynchronous cleanup so a late signal
        # cannot create a new shutdown task after it has been checked.
        accepting_shutdown = False
        for sig in registered:
            with suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(sig)
        cleanup_failure: Exception | None = None
        try:
            if shutdown_task is not None:
                try:
                    await _join_owned_task(shutdown_task)
                except Exception as exc:
                    cleanup_failure = exc
        finally:
            # Always stop presence reporting, even when graceful shutdown
            # fails or this caller is cancelled while waiting for it.
            if heartbeat is not None:
                heartbeat.cancel()
                try:
                    await _join_owned_task(heartbeat)
                except Exception as exc:
                    if cleanup_failure is None:
                        cleanup_failure = exc
                    else:
                        logging.getLogger(__name__).warning(
                            "Incident worker heartbeat cleanup failed: class=%s",
                            type(exc).__name__,
                        )
        if cleanup_failure is not None:
            if primary_failure is None:
                raise cleanup_failure
            logging.getLogger(__name__).warning(
                "Incident worker cleanup failed after primary failure: class=%s",
                type(cleanup_failure).__name__,
            )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from backend.database import run_worker
    asyncio.run(run_worker(main))
