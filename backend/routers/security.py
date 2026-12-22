"""Authenticated read-only security telemetry analysis, connector registry, and forecasting routes.

Strictly read-only: never authorizes response effects, never promotes models, and
enforces tenant isolation against the authenticated request tenant.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.agentic_defense import AGENT_CONTRACTS, AgenticDefenseControlPlane, UntrustedContentEnvelope
from backend.auth import local_operator, local_tenant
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


def register_security_routes(app: FastAPI) -> None:
    app.add_api_route("/v1/security/connectors", list_security_connectors, methods=["GET"])
    app.add_api_route("/v1/security/analyze", analyze_security_telemetry, methods=["POST"])
    app.add_api_route("/v1/security/forecast", forecast_security_metric, methods=["POST"])
    app.add_api_route("/v1/security/agents", list_defensive_agents, methods=["GET"])
    app.add_api_route("/v1/security/investigate", run_agentic_investigation, methods=["POST"])
