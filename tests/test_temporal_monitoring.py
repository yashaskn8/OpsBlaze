"""Native Temporal activity retry with the read-only monitoring workflow."""

from uuid import uuid4

import pytest
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from backend.workflows.monitoring import MonitoringWorkflow


@pytest.mark.integration
@pytest.mark.asyncio
async def test_monitoring_workflow_retries_read_only_activity():
    run_id = str(uuid4())
    request = {"run_id": run_id, "tenant": "tenant", "source": "monitor", "config_sha256": "a" * 64}
    attempts = []

    @activity.defn(name="collect_monitoring_review")
    async def collect(payload: dict) -> dict:
        assert payload == request
        attempts.append(activity.info().attempt)
        if len(attempts) == 1:
            raise ApplicationError("temporary test failure")
        return {"run_id": run_id, "snapshot_sha256": "b" * 64,
                "scope": "READ_ONLY_MONITORING_RUN", "promotion_eligible": False}

    async with await WorkflowEnvironment.start_local() as env:
        queue = "monitoring-test-" + run_id
        async with Worker(env.client, task_queue=queue, workflows=[MonitoringWorkflow], activities=[collect]):
            result = await env.client.execute_workflow(MonitoringWorkflow.run, request,
                                                       id="monitoring-" + run_id, task_queue=queue)
        assert attempts == [1, 2]
        assert result["snapshot_sha256"] == "b" * 64 and result["promotion_eligible"] is False
