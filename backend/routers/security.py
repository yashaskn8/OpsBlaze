"""Authenticated read-only security telemetry analysis, connector registry, and forecasting routes.

Strictly read-only: never authorizes response effects, never promotes models, and
enforces tenant isolation against the authenticated request tenant.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import Depends, FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from backend.agent_execution_budget import AgentCapacityExceeded
from backend.agentic_defense import (
    AGENT_CONTRACTS,
    ALL_ANALYTICAL_AGENT_CONTRACTS,
    CONTROLLED_EXECUTOR_CONTRACT,
    AgentBudgetExceeded,
    AgenticDefenseControlPlane,
    AgentSuspendedError,
    AgentTrustViolation,
    UntrustedContentEnvelope,
)
from backend.agentic_defense_store import (
    GLOBAL_SCOPE,
    run_durable_investigation,
    set_suspension_state,
    verify_durable_audit_chain,
)
from backend.auth import local_operator, local_reviewer, local_tenant
from backend.controlled_response import (
    ControlledDefensiveResponseExecutor,
    IsolatedContainmentSandbox,
    ResponseAuthorizationError,
    ResponsePreconditionError,
    sign_response_authorization,
    verify_recovery_and_outcomes,
)
from backend.database import get_session_maker
from backend.models import AgenticInvestigation, AgenticSuspensionControl
from backend.security_analytics import analyze
from backend.security_app_finance import (
    ApplicationApiObservation,
    FinancialTransactionObservation,
)
from backend.security_connectors import CONNECTORS
from backend.security_forecasting import (
    MAX_FORECAST_ABS,
    MAX_FORECAST_STEP_SECONDS,
    forecast_series,
)
from backend.security_infra_data import DataAccessObservation
from backend.security_ingest import AnySecurityEvent, SecurityEvent, SecurityEventV2


class DependencyGraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edges: list[tuple[str, str]] = Field(default_factory=list, max_length=500)
    expected_pin: str = Field(min_length=64, max_length=64)


class SecurityAnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    as_of: AwareDatetime | None = None
    graph: DependencyGraphInput | None = None


ForecastValue = Annotated[float, Field(strict=True, ge=-MAX_FORECAST_ABS, le=MAX_FORECAST_ABS)]


class SecurityForecastRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: list[ForecastValue | None] = Field(min_length=1, max_length=500)
    horizons: list[Annotated[int, Field(strict=True, ge=1, le=24)]] = Field(default_factory=lambda: [1, 3, 6], min_length=1, max_length=6)
    lower_bound: ForecastValue | None = 0.0
    upper_bound: ForecastValue | None = None
    step_seconds: Annotated[int, Field(
        strict=True, ge=1, le=MAX_FORECAST_STEP_SECONDS,
        description="Declared seconds per regular calendar slot; keep missing slots as null. "
        "No timestamp parsing or irregular-cadence inference.",
    )] = 300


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
    if payload.as_of is None:
        # Analytics requires complete, right-open five-minute windows. An
        # omitted cutoff means the last completed boundary, not a partial
        # window whose wall-clock timestamp the core would reject.
        current = datetime.now(UTC)
        now = current.replace(minute=current.minute // 5 * 5, second=0, microsecond=0)
    else:
        now = payload.as_of.astimezone(UTC)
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
            step_seconds=payload.step_seconds,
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


def _wrap_telemetry_notes(notes: list[dict[str, str]]) -> list[UntrustedContentEnvelope]:
    """Bound untrusted text before hashing; malformed input is a client error.

    Preserve the existing empty-source/text defaults. Never expose note contents
    in errors, or let validation progress into a durable transaction.
    """
    envelopes = []
    for note in notes:
        source = note.get("source") or "external"
        text = note.get("text") or ""
        if len(source) > 128 or len(text) > 16_384:
            raise HTTPException(422, "invalid untrusted telemetry note")
        try:
            envelopes.append(UntrustedContentEnvelope.wrap(
                source=source, content_type="telemetry_note", text=text,
            ))
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "invalid untrusted telemetry note") from exc
    return envelopes


class SecurityInvestigateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    as_of: AwareDatetime | None = None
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
    envelopes = _wrap_telemetry_notes(payload.untrusted_notes)
    plane = AgenticDefenseControlPlane()
    try:
        return plane.investigate(
            tenant=tenant_id, events=parsed_events, until=now, graph=graph_dict, untrusted_notes=envelopes,
        )
    except AgentSuspendedError as exc:
        raise HTTPException(423, str(exc)) from exc
    except AgentTrustViolation as exc:
        raise HTTPException(403, str(exc)) from exc
    except AgentCapacityExceeded as exc:
        raise HTTPException(503, "Analytical capacity unavailable; retry later") from exc
    except (AgentBudgetExceeded, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


class DurableInvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=4, max_length=128)
    events: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    as_of: AwareDatetime | None = None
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
    envelopes = _wrap_telemetry_notes(payload.untrusted_notes)
    try:
        async with get_session_maker()() as session, session.begin():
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
    except AgentCapacityExceeded as exc:
        raise HTTPException(503, "Analytical capacity unavailable; retry later") from exc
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
    """Persistently suspend or resume admission of durable investigations for this tenant."""
    async with get_session_maker()() as session, session.begin():
        res = await set_suspension_state(
            session,
            scope_key=tenant_id,
            suspended=payload.suspended,
            reason=payload.reason,
            updated_by=operator,
        )
    res["effect_authorized"] = False
    return res


class FreshnessReportInput(BaseModel):
    """Typed fields consumed by telemetry integrity; absence remains unknown."""

    model_config = ConfigDict(extra="allow", strict=True)

    checked: bool | None = None
    missing_or_stale_sources: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(
        default=None, max_length=500,
    )


AssetCriticalityTier = Annotated[int, Field(strict=True, ge=1, le=4)]


class OmegaXInvestigateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    as_of: AwareDatetime | None = None
    graph: DependencyGraphInput | None = None
    freshness_report: FreshnessReportInput | None = None
    untrusted_notes: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    api_observations: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    financial_transactions: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    data_observations: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    asset_criticality: dict[Annotated[str, Field(min_length=1, max_length=128)], AssetCriticalityTier] = Field(
        default_factory=dict, max_length=500,
    )


class SandboxResponseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation_id: str = Field(min_length=4, max_length=128)
    recommendation_id: str = Field(min_length=4, max_length=64)
    action_type: str = Field(min_length=3, max_length=64)
    target_asset: str = Field(min_length=1, max_length=96)
    target_owner: str = Field(min_length=2, max_length=64)
    approved_scope: str = Field(min_length=3, max_length=128)
    idempotency_key: str = Field(min_length=4, max_length=128)
    rollback_after_verify: bool = False


_PROCESS_SANDBOX = IsolatedContainmentSandbox()
_PROCESS_EXECUTOR = ControlledDefensiveResponseExecutor(sandbox=_PROCESS_SANDBOX)


async def list_omega_x_agents(
    tenant_id: str = Depends(local_tenant),
) -> dict[str, Any]:
    """Return read-only inventory of all 20 TITAN OMEGA X defensive runtime responsibilities."""
    return {
        "tenant_id": tenant_id,
        "total_runtime_responsibilities": len(ALL_ANALYTICAL_AGENT_CONTRACTS) + 1,
        "analytical_agent_count": len(ALL_ANALYTICAL_AGENT_CONTRACTS),
        "analytical_agents": [
            {
                "agent_number": c.agent_number,
                "role_id": c.role_id,
                "name": c.name,
                "domain": c.domain,
                "service_identity": c.service_identity,
                "allowed_tools": sorted(c.allowed_tools),
                "can_mutate": c.can_mutate,
                "requires_independent_approval": c.requires_independent_approval,
            }
            for c in sorted(ALL_ANALYTICAL_AGENT_CONTRACTS.values(), key=lambda x: x.agent_number)
        ],
        "isolated_executor_component": {
            "component_number": CONTROLLED_EXECUTOR_CONTRACT.component_number,
            "component_id": CONTROLLED_EXECUTOR_CONTRACT.component_id,
            "name": CONTROLLED_EXECUTOR_CONTRACT.name,
            "is_analytical_agent": CONTROLLED_EXECUTOR_CONTRACT.is_analytical_agent,
            "allowed_environments": sorted(CONTROLLED_EXECUTOR_CONTRACT.allowed_environments),
            "real_world_effect_authorized": CONTROLLED_EXECUTOR_CONTRACT.real_world_effect_authorized,
            "requires_independent_signed_authorization": CONTROLLED_EXECUTOR_CONTRACT.requires_independent_signed_authorization,
            "supports_rollback": CONTROLLED_EXECUTOR_CONTRACT.supports_rollback,
        },
        "effect_authorized": False,
        "promotion_eligible": False,
    }


async def run_omega_x_investigation(
    payload: OmegaXInvestigateRequest,
    tenant_id: str = Depends(local_tenant),
    _operator: str = Depends(local_operator),
) -> dict[str, Any]:
    """Execute bounded concurrent 19-agent TITAN OMEGA X collaborative investigation."""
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
    envelopes = _wrap_telemetry_notes(payload.untrusted_notes)
    try:
        api_obs = [ApplicationApiObservation.model_validate_json(json.dumps(x)) for x in payload.api_observations]
        fin_txns = [FinancialTransactionObservation.model_validate_json(json.dumps(x)) for x in payload.financial_transactions]
        data_obs = [DataAccessObservation.model_validate_json(json.dumps(x)) for x in payload.data_observations]
    except (ValidationError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"invalid extended observation: {exc}") from exc
    if any(a.tenant != tenant_id for a in api_obs) or any(f.tenant != tenant_id for f in fin_txns) or any(d.tenant != tenant_id for d in data_obs):
        raise HTTPException(403, "cross-tenant extended observation rejected")

    plane = AgenticDefenseControlPlane()
    try:
        return plane.investigate_omega_x(
            tenant=tenant_id,
            events=parsed_events,
            until=now,
            graph=graph_dict,
            freshness_report=(payload.freshness_report.model_dump(exclude_none=True)
                              if payload.freshness_report is not None else None),
            untrusted_notes=envelopes,
            api_observations=api_obs,
            financial_transactions=fin_txns,
            data_observations=data_obs,
            asset_criticality=payload.asset_criticality or None,
        )
    except AgentSuspendedError as exc:
        raise HTTPException(423, str(exc)) from exc
    except AgentTrustViolation as exc:
        raise HTTPException(403, str(exc)) from exc
    except AgentCapacityExceeded as exc:
        raise HTTPException(503, "Analytical capacity unavailable; retry later") from exc
    except (AgentBudgetExceeded, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


async def execute_omega_x_sandbox_response(
    payload: SandboxResponseRequest,
    tenant_id: str = Depends(local_tenant),
    reviewer: str = Depends(local_reviewer),
) -> dict[str, Any]:
    """Execute an independently reviewer-authorized action strictly in the isolated sandbox."""
    if _PROCESS_SANDBOX.observe_read_only(tenant=tenant_id, target_asset=payload.target_asset) is None:
        _PROCESS_SANDBOX.register_target(
            tenant=tenant_id, target_asset=payload.target_asset, owner=payload.target_owner, healthy=True, version=1
        )
    obs_before = _PROCESS_SANDBOX.observe_read_only(tenant=tenant_id, target_asset=payload.target_asset)
    if obs_before is None:
        raise HTTPException(500, "isolated sandbox target initialization failed")
    # Independent reviewer signs a short-lived sandbox-only authorization grant
    auth_key = Ed25519PrivateKey.generate()
    grant = sign_response_authorization(
        tenant=tenant_id,
        investigation_id=payload.investigation_id,
        recommendation_id=payload.recommendation_id,
        action_type=payload.action_type,
        target_asset=payload.target_asset,
        target_owner=payload.target_owner,
        approved_scope=payload.approved_scope,
        authorizer_id=reviewer,
        private_key=auth_key,
        environment="authorized_isolated_sandbox",
    )
    try:
        receipt = _PROCESS_EXECUTOR.execute_authorized_action(
            grant=grant,
            authorizer_public_key=auth_key.public_key(),
            idempotency_key=payload.idempotency_key,
            expected_version=int(obs_before["version"]),
            fence=int(obs_before["fence"]) + 1,
        )
        recovery_after_apply, _ = verify_recovery_and_outcomes(
            tenant=tenant_id,
            investigation_id=payload.investigation_id,
            sandbox=_PROCESS_SANDBOX,
            receipt=receipt,
        )
        rollback_verification = None
        if payload.rollback_after_verify:
            rb_receipt = _PROCESS_EXECUTOR.execute_rollback(tenant=tenant_id, effect_id=receipt.effect_id)
            rollback_verification, _ = verify_recovery_and_outcomes(
                tenant=tenant_id,
                investigation_id=payload.investigation_id,
                sandbox=_PROCESS_SANDBOX,
                receipt=rb_receipt,
            )
    except ResponseAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ResponsePreconditionError as exc:
        raise HTTPException(409, str(exc)) from exc

    return {
        "tenant_id": tenant_id,
        "environment": "authorized_isolated_sandbox",
        "authorizer_id": reviewer,
        "grant_id": grant.grant_id,
        "effect_id": receipt.effect_id,
        "receipt_state": receipt.state,
        "receipt_sha256": receipt.receipt_sha256,
        "recovery_verification": recovery_after_apply,
        "rollback_verification": rollback_verification,
        "real_world_effect_authorized": False,
        "promotion_eligible": False,
    }


_MAX_LOCAL_SUMMARY_BYTES = 1024 * 1024


def _read_summary_object(path: Path) -> dict[str, Any] | None:
    """A missing or malformed local evidence artifact is not a successful load.

    The authenticated status response must remain JSON-serializable; Python's
    permissive JSON decoder otherwise accepts NaN, infinity and overflow.
    Shape and supported schema checks here do not establish artifact provenance.
    """
    if not path.is_file():
        return None
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_LOCAL_SUMMARY_BYTES + 1)
        if len(data) > _MAX_LOCAL_SUMMARY_BYTES:
            return None
        document = json.loads(data.decode("utf-8"))
        if not isinstance(document, dict):
            return None
        json.dumps(document, allow_nan=False)
        return document
    except (OSError, ValueError, TypeError, RecursionError):
        return None


async def get_omega_x_workbench_status(
    tenant_id: str = Depends(local_tenant),
) -> dict[str, Any]:
    """Return real backend-backed status: durable investigations, suspension, benchmarks & blockers."""
    recent_investigations: list[dict[str, Any]] = []
    tenant_suspended = False
    global_suspended = False
    db_status = "connected"
    try:
        async with get_session_maker()() as session:
            inv_rows = (
                await session.scalars(
                    select(AgenticInvestigation)
                    .where(AgenticInvestigation.tenant_id == tenant_id)
                    .order_by(AgenticInvestigation.created_at.desc())
                    .limit(10)
                )
            ).all()
            for r in inv_rows:
                recent_investigations.append({
                    "investigation_id": str(r.id),
                    "idempotency_key": r.idempotency_key,
                    "status": r.status,
                    "steps_used": r.steps_used,
                    "audit_head_hash": r.audit_head_hash,
                    "created_at": r.created_at.isoformat(),
                    "agents_invoked": (r.result_payload or {}).get("agents_invoked", 0),
                    "verdict": ((r.result_payload or {}).get("independent_verification") or {}).get("verdict", "UNKNOWN"),
                })
            susp_rows = (
                await session.scalars(
                    select(AgenticSuspensionControl).where(
                        AgenticSuspensionControl.scope_key.in_([GLOBAL_SCOPE, tenant_id])
                    )
                )
            ).all()
            for sr in susp_rows:
                if sr.scope_key == GLOBAL_SCOPE and sr.suspended:
                    global_suspended = True
                if sr.scope_key == tenant_id and sr.suspended:
                    tenant_suspended = True
    except Exception:
        db_status = "unavailable"

    root = Path(__file__).resolve().parents[2]
    blockers_path = root / "docs/engineering/TITAN_OMEGA_BLOCKER_LEDGER.json"
    gates_summary: dict[str, Any] = {}
    bdoc = _read_summary_object(blockers_path)
    if bdoc is not None:
        gates = bdoc.get("gates")
        if isinstance(gates, dict) and all(
            isinstance(info, dict) and all(
                key not in info or isinstance(info[key], str) for key in ("status", "reason")
            )
            for info in gates.values()
        ):
            gates_summary = gates

    ox_bench_path = root / "docs/engineering/TITAN_OMEGA_X_BLIND_EVALUATION_RESULTS.json"
    benchmark_summary = _read_summary_object(ox_bench_path)
    if benchmark_summary is not None and benchmark_summary.get("schema_version") != "titan-omega-x-blind-evaluation/v1":
        benchmark_summary = None

    return {
        "tenant_id": tenant_id,
        "database_status": db_status,
        "total_runtime_responsibilities": len(ALL_ANALYTICAL_AGENT_CONTRACTS) + 1,
        "analytical_agent_count": len(ALL_ANALYTICAL_AGENT_CONTRACTS),
        "suspension": {
            "global_suspended": global_suspended,
            "tenant_suspended": tenant_suspended,
        },
        "recent_durable_investigations": recent_investigations,
        "benchmark_evidence": benchmark_summary,
        "production_blockers": gates_summary,
        "effect_authorized": False,
        "real_world_effect_authorized": False,
        "promotion_eligible": False,
    }


def register_security_routes(app: FastAPI) -> None:
    app.add_api_route("/v1/security/connectors", list_security_connectors, methods=["GET"])
    app.add_api_route("/v1/security/analyze", analyze_security_telemetry, methods=["POST"])
    app.add_api_route("/v1/security/forecast", forecast_security_metric, methods=["POST"])
    app.add_api_route("/v1/security/agents", list_defensive_agents, methods=["GET"])
    app.add_api_route("/v1/security/investigate", run_agentic_investigation, methods=["POST"])
    app.add_api_route("/v1/security/investigations/durable", run_durable_agentic_investigation_route, methods=["POST"])
    app.add_api_route("/v1/security/investigations/{investigation_id}", verify_durable_investigation_route, methods=["GET"])
    app.add_api_route("/v1/security/suspension", toggle_tenant_suspension_route, methods=["POST"])
    app.add_api_route("/v1/security/omega-x/agents", list_omega_x_agents, methods=["GET"])
    app.add_api_route("/v1/security/omega-x/investigate", run_omega_x_investigation, methods=["POST"])
    app.add_api_route("/v1/security/omega-x/sandbox-response", execute_omega_x_sandbox_response, methods=["POST"])
    app.add_api_route("/v1/security/omega-x/status", get_omega_x_workbench_status, methods=["GET"])
