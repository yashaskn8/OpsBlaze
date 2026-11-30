"""External monitoring workflow; activities own all I/O."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn
class MonitoringWorkflow:
    @workflow.run
    async def run(self, request: dict) -> dict:
        return await workflow.execute_activity(
            "collect_monitoring_review",
            request,
            start_to_close_timeout=timedelta(seconds=150),
            schedule_to_close_timeout=timedelta(minutes=8),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
