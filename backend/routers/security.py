"""Authenticated read-only security telemetry analysis, connector registry, and forecasting routes.

Strictly read-only: never authorizes response effects, never promotes models, and
enforces tenant isolation against the authenticated request tenant.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.agentic_defense import (
    AGENT_CONTRACTS,
    AgentBudgetExceeded,
    AgenticDefenseControlPlane,
    AgentSuspendedError,
    AgentTrustViolation,
    UntrustedContentEnvelope,
)
from backend.agentic_defense_store import (
    run_durable_investigation,
    set_suspension_state,
    verify_durable_audit_chain,
)
from backend.auth import local_operator, local_tenant
from backend.database import get_session_maker
from backend.security_analytics import analyze
from backend.security_connectors import CONNECTORS
from backend.security_forecasting import forecast_series
from backend.security_ingest import AnySecurityEvent, SecurityEvent, SecurityEventV2


class DependencyGraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edges: list[tuple[str, str]] = Field(default_factory=list, max_length=500)
    expected_pin: str = Field(min_length=64, max_length=64)


class SecurityAnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    as_of: datetime | None = None
    graph: DependencyGraphInput | None = None


class SecurityForecastRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: list[float | None] = Field(min_length=1, max_length=500)
    horizons: list[Annotated[int, Field(ge=1, le=24)]] = Field(default_factory=lambda: [1, 3, 6], max_length=6)
    lower_bound: float | None = 0.0
    upper_bound: float | None = None


async def list_security_connectors(
    tenant_id: str = Depends(local_tenant),
) -> dict[str, Any]:
    """Return read-only inventory of supported defensive telemetry connectors."""
    return {
        "tenant_id": tenant_id,
        "schema_versions": [1, 2],
        "connectors": sorted(CONNECTORS.keys()),
        "mode": "read_only",
        "effect_authorized": False,
    }


async def analyze_security_telemetry(
    payload: SecurityAnalyzeRequest,
    tenant_id: str = Depends(local_tenant),
    _operator: str = Depends(local_operator),
) -> dict[str, Any]:
    """Run bounded defensive analytics, correlation, forecasting, and optional pinned-graph RCA."""
    parsed_events: list[AnySecurityEvent] = []
    for raw_item in payload.events:
        version = raw_item.get("version")
        if version not in (1, 2):
            raise HTTPException(422, "unsupported event version")
        model_cls = SecurityEvent if version == 1 else SecurityEventV2
        try:
            parsed_events.append(model_cls.model_validate_json(json.dumps(raw_item)))
        except (ValidationError, TypeError, ValueError) as exc:
            raise HTTPException(422, f"invalid security event: {exc}") from exc
    if any(event.tenant != tenant_id for event in parsed_events):
        raise HTTPException(403, "cross-tenant security telemetry rejected")
    if payload.as_of is not None and payload.as_of.tzinfo is None:
        raise HTTPException(422, "as_of timestamp must be timezone-aware")
    now = payload.as_of.astimezone(UTC) if payload.as_of is not None else datetime.now(UTC)
    graph_dict = (
        {"edges": [list(edge) for edge in payload.graph.edges], "expected_pin": payload.graph.expected_pin}
        if payload.graph is not None
        else None
    )
    try:
        result = analyze(parsed_events, tenant_id, now, graph=graph_dict)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result["effect_authorized"] = False
    result["promotion_eligible"] = False
    return result


async def forecast_security_metric(
    payload: SecurityForecastRequest,
    tenant_id: str = Depends(local_tenant),
    _operator: str = Depends(local_operator),
) -> dict[str, Any]:
    """Evaluate validated rolling-origin forecast against persistence baseline."""
    try:
        result = forecast_series(
            payload.values,
            horizons=tuple(payload.horizons),
            lower_bound=payload.lower_bound,
            upper_bound=payload.upper_bound,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "tenant_id": tenant_id,
        "forecast": result,
        "effect_authorized": False,
    }


class SecurityInvestigateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    as_of: datetime | None = None
    graph: DependencyGraphInput | None = None
    untrusted_notes: list[dict[str, str]] = Field(default_factory=list, max_length=20)


async def list_defensive_agents(
    tenant_id: str = Depends(local_tenant),
) -> dict[str, Any]:
    """Return read-only inventory of the 12 logical defensive agent contracts."""
    return {
        "tenant_id": tenant_id,
        "agent_count": len(AGENT_CONTRACTS),
        "agents": [
            {
                "role_id": c.role_id,
                "name": c.name,
                "service_identity": c.service_identity,
                "allowed_tools": sorted(c.allowed_tools),
                "max_steps": c.max_steps,
                "max_events": c.max_events,
                "can_mutate": c.can_mutate,
                "requires_independent_approval": c.requires_independent_approval,
            }
            for c in AGENT_CONTRACTS.values()
        ],
        "effect_authorized": False,
        "promotion_eligible": False,
    }


async def run_agentic_investigation(
    payload: SecurityInvestigateRequest,
    tenant_id: str = Depends(local_tenant),
    _operator: str = Depends(local_operator),
) -> dict[str, Any]:
    """Execute bounded read-only multi-agent defensive investigation for authenticated tenant."""
    parsed_events: list[AnySecurityEvent] = []
    for raw_item in payload.events:
        version = raw_item.get("version")
        if version not in (1, 2):
            raise HTTPException(422, "unsupported event version")
        model_cls = SecurityEvent if version == 1 else SecurityEventV2
        try:
            parsed_events.append(model_cls.model_validate_json(json.dumps(raw_item)))
        except (ValidationError, TypeError, ValueError) as exc:
            raise HTTPException(422, f"invalid security event: {exc}") from exc
    if any(event.tenant != tenant_id for event in parsed_events):
        raise HTTPException(403, "cross-tenant security telemetry rejected")
    if payload.as_of is not None and payload.as_of.tzinfo is None:
        raise HTTPException(422, "as_of timestamp must be timezone-aware")
    now = payload.as_of.astimezone(UTC) if payload.as_of is not None else datetime.now(UTC)
    graph_dict = (
        {"edges": [list(edge) for edge in payload.graph.edges], "expected_pin": payload.graph.expected_pin}
        if payload.graph is not None
        else None
    )
    envelopes = [
        UntrustedContentEnvelope.wrap(
            source=str(note.get("source") or "external"),
            content_type="telemetry_note",
            text=str(note.get("text") or ""),
        )
        for note in payload.untrusted_notes
    ]
    plane = AgenticDefenseControlPlane()
    try:
        return plane.investigate(
            tenant=tenant_id, events=parsed_events, until=now, graph=graph_dict, untrusted_notes=envelopes,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class DurableInvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=4, max_length=128)
    events: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    as_of: datetime | None = None
    graph: DependencyGraphInput | None = None
    untrusted_notes: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    max_steps: int = Field(default=32, ge=1, le=64)
    max_delegation_depth: int = Field(default=4, ge=1, le=4)
    deadline_seconds: float = Field(default=30.0, ge=1.0, le=300.0)


class SuspensionToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suspended: bool
    reason: str = Field(min_length=3, max_length=256)


async def run_durable_agentic_investigation_route(
    payload: DurableInvestigationRequest,
    tenant_id: str = Depends(local_tenant),
    _operator: str = Depends(local_operator),
) -> dict[str, Any]:
    """Run and persist an idempotent, tenant-scoped 12-agent defensive investigation."""
    parsed_events: list[AnySecurityEvent] = []
    for raw_item in payload.events:
        version = raw_item.get("version")
        if version not in (1, 2):
            raise HTTPException(422, "unsupported event version")
        model_cls = SecurityEvent if version == 1 else SecurityEventV2
        try:
            parsed_events.append(model_cls.model_validate_json(json.dumps(raw_item)))
        except (ValidationError, TypeError, ValueError) as exc:
            raise HTTPException(422, f"invalid security event: {exc}") from exc
    if any(event.tenant != tenant_id for event in parsed_events):
        raise HTTPException(403, "cross-tenant security telemetry rejected")
    if payload.as_of is not None and payload.as_of.tzinfo is None:
        raise HTTPException(422, "as_of timestamp must be timezone-aware")
    now = payload.as_of.astimezone(UTC) if payload.as_of is not None else datetime.now(UTC)
    graph_dict = (
        {"edges": [list(edge) for edge in payload.graph.edges], "expected_pin": payload.graph.expected_pin}
        if payload.graph is not None
        else None
    )
    envelopes = [
        UntrustedContentEnvelope.wrap(
            source=str(note.get("source") or "external"),
            content_type="telemetry_note",
            text=str(note.get("text") or ""),
        )
        for note in payload.untrusted_notes
    ]
    try:
        async with get_session_maker()() as session:
            async with session.begin():
                return await run_durable_investigation(
                    session,
                    tenant_id=tenant_id,
                    idempotency_key=payload.idempotency_key,
                    events=parsed_events,
                    until=now,
                    graph=graph_dict,
                    untrusted_notes=envelopes,
                    max_steps=payload.max_steps,
                    max_delegation_depth=payload.max_delegation_depth,
                    deadline_seconds=payload.deadline_seconds,
                )
    except AgentSuspendedError as exc:
        raise HTTPException(423, str(exc)) from exc
    except AgentTrustViolation as exc:
        raise HTTPException(403, str(exc)) from exc
    except (AgentBudgetExceeded, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


async def verify_durable_investigation_route(
    investigation_id: UUID,
    tenant_id: str = Depends(local_tenant),
    _operator: str = Depends(local_operator),
) -> dict[str, Any]:
    """Independently verify persisted audit chain and status for a tenant's investigation."""
    async with get_session_maker()() as session:
        try:
            return await verify_durable_audit_chain(
                session, tenant_id=tenant_id, investigation_id=investigation_id,
            )
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc


async def toggle_tenant_suspension_route(
    payload: SuspensionToggleRequest,
    tenant_id: str = Depends(local_tenant),
    operator: str = Depends(local_operator),
) -> dict[str, Any]:
    """Persistently enable or lift tenant emergency suspension for agentic investigations."""
    async with get_session_maker()() as session:
        async with session.begin():
            res = await set_suspension_state(
                session,
                scope_key=tenant_id,
                suspended=payload.suspended,
                reason=payload.reason,
                updated_by=operator,
            )
    res["effect_authorized"] = False
    return res


def register_security_routes(app: FastAPI) -> None:
    app.add_api_route("/v1/security/connectors", list_security_connectors, methods=["GET"])
    app.add_api_route("/v1/security/analyze", analyze_security_telemetry, methods=["POST"])
    app.add_api_route("/v1/security/forecast", forecast_security_metric, methods=["POST"])
    app.add_api_route("/v1/security/agents", list_defensive_agents, methods=["GET"])
    app.add_api_route("/v1/security/investigate", run_agentic_investigation, methods=["POST"])
    app.add_api_route("/v1/security/investigations/durable", run_durable_agentic_investigation_route, methods=["POST"])
    app.add_api_route("/v1/security/investigations/{investigation_id}", verify_durable_investigation_route, methods=["GET"])
    app.add_api_route("/v1/security/suspension", toggle_tenant_suspension_route, methods=["POST"])
