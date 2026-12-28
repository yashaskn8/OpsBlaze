"""Temporal activities bridging AgenticDefenseWorkflow to durable PostgreSQL persistence."""

from __future__ import annotations

import json
from typing import Any

from temporalio import activity

from backend.agent_evidence_admission import utc_instant
from backend.agent_execution_budget import ExecutionLimits
from backend.agentic_defense import UntrustedContentEnvelope
from backend.agentic_defense_store import (
    cancel_durable_investigation,
    run_durable_investigation,
)
from backend.database import get_session_maker
from backend.security_ingest import AnySecurityEvent, SecurityEvent, SecurityEventV2


def _activity_identity(request: dict[str, Any]) -> tuple[str, str]:
    if type(request) is not dict:
        raise ValueError("invalid durable investigation request")
    tenant, key = request.get("tenant_id"), request.get("idempotency_key")
    if (type(tenant) is not str or not 1 <= len(tenant) <= 64 or tenant.strip() != tenant
            or type(key) is not str or not 1 <= len(key) <= 128 or not key.strip()):
        raise ValueError("invalid durable investigation identity")
    return tenant, key


def _parse_events(raw_events: list[dict[str, Any]]) -> list[AnySecurityEvent]:
    if type(raw_events) is not list or len(raw_events) > 2000:
        raise ValueError("invalid bounded activity event roster")
    parsed: list[AnySecurityEvent] = []
    for raw in raw_events:
        if type(raw) is not dict or type(raw.get("version")) is not int or raw["version"] not in (1, 2):
            raise ValueError("invalid activity event version or shape")
        cls = SecurityEvent if raw["version"] == 1 else SecurityEventV2
        try:
            parsed.append(cls.model_validate_json(json.dumps(raw)))
        except (TypeError, ValueError):
            raise ValueError("invalid activity security event") from None
    return parsed


def _parse_notes(raw_notes: object) -> list[UntrustedContentEnvelope]:
    if type(raw_notes) is not list or len(raw_notes) > 20:
        raise ValueError("invalid bounded activity telemetry notes")
    notes = []
    for note in raw_notes:
        if type(note) is not dict:
            raise ValueError("invalid activity telemetry note")
        source, text = note.get("source", ""), note.get("text", "")
        if (type(source) is not str or len(source) > 128
                or type(text) is not str or len(text) > 16384):
            raise ValueError("invalid activity telemetry note")
        try:
            notes.append(UntrustedContentEnvelope.wrap(
                source=source or "external", content_type="telemetry_note", text=text,
            ))
        except (TypeError, ValueError):
            raise ValueError("invalid activity telemetry note") from None
    return notes


@activity.defn(name="execute_durable_agentic_investigation")
async def execute_durable_agentic_investigation(request: dict[str, Any]) -> dict[str, Any]:
    """Run idempotent, PostgreSQL-persisted 12-agent defensive investigation inside Temporal.

    Emits structured Temporal heartbeats and inspects prior heartbeat_details on retry so
    progress survives worker interruptions and activity failures on Temporal Server >= 1.16.
    """
    info = activity.info()
    prior_heartbeats = list(info.heartbeat_details)
    resumed_from = prior_heartbeats[-1] if prior_heartbeats else None

    # Validate the direct Temporal boundary before any heartbeat or durable
    # transaction. This is not the HTTP route and must not rely on its schema.
    tenant, key = _activity_identity(request)
    extended = request.get("include_extended_agents", False)
    if type(extended) is not bool:
        raise ValueError("invalid extended-agents flag")
    limits = ExecutionLimits(
        max_steps=request.get("max_steps", 64 if extended else 32),
        max_delegation_depth=request.get("max_delegation_depth", 4),
        max_events=2000,
        deadline_seconds=request.get("deadline_seconds", 30.0),
        max_concurrency=4,
    )
    until = utc_instant(request.get("until"))
    if until is None:
        raise ValueError("timezone-aware investigation cutoff required")
    events = _parse_events(request.get("events", []))
    if any(e.tenant != tenant for e in events):
        raise PermissionError("cross-tenant security telemetry rejected")
    notes = _parse_notes(request.get("untrusted_notes", []))
    graph, freshness = request.get("graph"), request.get("freshness_report")
    if ((graph is not None and type(graph) is not dict)
            or (freshness is not None and type(freshness) is not dict)):
        raise ValueError("invalid activity evidence context")
    activity.heartbeat({
        "stage": "telemetry_validated",
        "tenant_id": tenant,
        "idempotency_key": key,
        "events_validated": len(events),
        "attempt": info.attempt,
    })
    async with get_session_maker()() as session, session.begin():
        result = await run_durable_investigation(
            session,
            tenant_id=tenant,
            idempotency_key=key,
            events=events,
            until=until,
            graph=graph,
            freshness_report=freshness,
            untrusted_notes=notes,
            max_steps=limits.max_steps,
            max_delegation_depth=limits.max_delegation_depth,
            deadline_seconds=limits.deadline_seconds,
            include_extended_agents=extended,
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
    tenant, key = _activity_identity(request)
    reason = request.get("reason")
    if reason is None or reason == "":
        reason = "temporal_workflow_cancelled"
    if type(reason) is not str or len(reason) > 256:
        raise ValueError("invalid durable cancellation reason")
    async with get_session_maker()() as session, session.begin():
        return await cancel_durable_investigation(
            session,
            tenant_id=tenant,
            idempotency_key=key,
            reason=reason,
        )
