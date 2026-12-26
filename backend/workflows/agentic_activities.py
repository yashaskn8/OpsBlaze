"""Temporal activities bridging AgenticDefenseWorkflow to durable PostgreSQL persistence."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from temporalio import activity

from backend.agentic_defense import UntrustedContentEnvelope
from backend.agentic_defense_store import (
    cancel_durable_investigation,
    run_durable_investigation,
)
from backend.database import get_session_maker
from backend.security_ingest import AnySecurityEvent, SecurityEvent, SecurityEventV2


def _parse_events(raw_events: list[dict[str, Any]]) -> list[AnySecurityEvent]:
    parsed: list[AnySecurityEvent] = []
    for raw in raw_events:
        v = raw.get("version")
        cls = SecurityEvent if v == 1 else SecurityEventV2
        parsed.append(cls.model_validate_json(json.dumps(raw)))
    return parsed


@activity.defn(name="execute_durable_agentic_investigation")
async def execute_durable_agentic_investigation(request: dict[str, Any]) -> dict[str, Any]:
    """Run idempotent, PostgreSQL-persisted 12-agent defensive investigation inside Temporal.

    Emits structured Temporal heartbeats and inspects prior heartbeat_details on retry so
    progress survives worker interruptions and activity failures on Temporal Server >= 1.16.
    """
    info = activity.info()
    prior_heartbeats = list(info.heartbeat_details)
    resumed_from = prior_heartbeats[-1] if prior_heartbeats else None

    events = _parse_events(list(request.get("events") or []))
    until = datetime.fromisoformat(str(request["until"])).astimezone(UTC)
    notes = [
        UntrustedContentEnvelope.wrap(
            source=str(n.get("source") or "external"),
            content_type="telemetry_note",
            text=str(n.get("text") or ""),
        )
        for n in (request.get("untrusted_notes") or [])
    ]
    activity.heartbeat({
        "stage": "telemetry_validated",
        "tenant_id": str(request["tenant_id"]),
        "idempotency_key": str(request["idempotency_key"]),
        "events_validated": len(events),
        "attempt": info.attempt,
    })
    async with get_session_maker()() as session:
        async with session.begin():
            result = await run_durable_investigation(
                session,
                tenant_id=str(request["tenant_id"]),
                idempotency_key=str(request["idempotency_key"]),
                events=events,
                until=until,
                graph=request.get("graph"),
                freshness_report=request.get("freshness_report"),
                untrusted_notes=notes,
                max_steps=int(request.get("max_steps", 64 if request.get("include_extended_agents") else 32)),
                max_delegation_depth=int(request.get("max_delegation_depth", 4)),
                deadline_seconds=float(request.get("deadline_seconds", 30.0)),
                include_extended_agents=bool(request.get("include_extended_agents", False)),
            )
    activity.heartbeat({
        "stage": "persisted",
        "investigation_id": result["investigation_id"],
        "agents_invoked": result.get("result", {}).get("agents_invoked", 0),
        "attempt": info.attempt,
    })
    if resumed_from is not None:
        result["resumed_from_heartbeat"] = resumed_from
    return result


@activity.defn(name="cancel_durable_agentic_investigation")
async def cancel_durable_agentic_investigation(request: dict[str, Any]) -> dict[str, Any]:
    """Durably persist investigation cancellation in PostgreSQL."""
    async with get_session_maker()() as session:
        async with session.begin():
            return await cancel_durable_investigation(
                session,
                tenant_id=str(request["tenant_id"]),
                idempotency_key=str(request["idempotency_key"]),
                reason=str(request.get("reason") or "temporal_workflow_cancelled"),
            )
