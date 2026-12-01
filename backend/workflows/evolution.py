"""Review-only durable evolution workflow; all I/O is in the activity."""
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn
class EvolutionWorkflow:
    @workflow.run
    async def run(self) -> dict:
        return await workflow.execute_activity(
            "run_disposable_evolution",
            start_to_close_timeout=timedelta(minutes=4),
            schedule_to_close_timeout=timedelta(minutes=5),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
