"""Deterministic Temporal workflow for durable 12-agent defensive investigations.

Strictly isolated from I/O, HTTP, database, and effect layers for replay safety.
Supports bounded timeouts, retries, durable cancellation handling, and zero mutation authority.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn
class AgenticDefenseWorkflow:
    """Durable, replay-safe workflow orchestrating bounded read-only defensive investigation."""

    def __init__(self) -> None:
        self._status = "PENDING"
        self._cancel_reason: str | None = None

    @workflow.signal
    def request_cancel(self, reason: str = "operator_requested") -> None:
        self._cancel_reason = reason

    @workflow.query
    def current_status(self) -> dict:
        return {
            "status": self._status,
            "cancel_reason": self._cancel_reason,
            "effect_authorized": False,
            "promotion_eligible": False,
        }

    @workflow.run
    async def run(self, request: dict) -> dict:
        self._status = "RUNNING"
        timeout_s = max(5, min(int(request.get("deadline_seconds", 60)), 300))
        if self._cancel_reason is not None:
            self._status = "CANCELLED"
            return await workflow.execute_activity(
                "cancel_durable_agentic_investigation",
                {
                    "tenant_id": request["tenant_id"],
                    "idempotency_key": request["idempotency_key"],
                    "reason": self._cancel_reason,
                },
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        try:
            result = await workflow.execute_activity(
                "execute_durable_agentic_investigation",
                request,
                start_to_close_timeout=timedelta(seconds=timeout_s),
                schedule_to_close_timeout=timedelta(seconds=timeout_s * 3),
                heartbeat_timeout=timedelta(seconds=min(30, timeout_s)),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            self._status = str(result.get("status", "COMPLETED"))
            return result
        except asyncio.CancelledError:
            self._status = "CANCELLED"
            await workflow.execute_activity(
                "cancel_durable_agentic_investigation",
                {
                    "tenant_id": request["tenant_id"],
                    "idempotency_key": request["idempotency_key"],
                    "reason": self._cancel_reason or "temporal_workflow_cancelled",
                },
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise
