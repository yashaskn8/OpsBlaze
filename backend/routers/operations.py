"""Operational readiness and bounded operator maintenance HTTP routes."""

import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth import local_operator, local_security_admin, local_tenant
from backend.database import get_session
from backend.incident_coordination import (
    CoordinationConflict,
    CoordinationEdit,
    edit_coordination,
)
from backend.settings import Settings, get_settings

READINESS_DATABASE_TIMEOUT_SECONDS = 3


async def readiness(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    from sqlalchemy import text

    from backend.auth import configured_identity
    from backend.temporal_connection import validate_temporal_transport
    from backend.workers.heartbeat import (
        MULTIHOST_ROLES,
        REQUIRED_ROLES,
        present_worker_host_counts,
        present_workers,
    )
    from backend.workers.temporal_health import check_temporal_health

    if settings.environment == "production":
        if not configured_identity(settings):
            raise HTTPException(503, "production identity provider is not configured")
        from backend.workers.experience_projector import (
            validate_projector_identity_reference,
        )

        try:
            # The API must not hold the projector database password. A
            # separate worker validates its scoped login and privileges.
            # Readiness also requires that worker's fresh heartbeat.
            validate_projector_identity_reference(settings)
        except ValueError as exc:
            raise HTTPException(
                503, "dedicated experience projector credentials not configured",
            ) from exc

    try:
        async with asyncio.timeout(READINESS_DATABASE_TIMEOUT_SECONDS):
            await session.execute(text("SELECT 1"))
            if settings.environment == "production":
                present = await present_workers(
                    session,
                    max_age_seconds=settings.worker_stale_seconds,
                )
                if not REQUIRED_ROLES.issubset(present):
                    raise HTTPException(503, "required worker heartbeat missing or stale")
                if settings.min_distinct_worker_hosts > 1:
                    host_counts = await present_worker_host_counts(
                        session,
                        max_age_seconds=settings.worker_stale_seconds,
                    )
                    if any(
                        host_counts[role] < settings.min_distinct_worker_hosts
                        for role in MULTIHOST_ROLES
                    ):
                        raise HTTPException(
                            503, "configured multi-host worker presence not observed",
                        )
            # Never hold an active PostgreSQL read transaction over an RPC.
            await session.rollback()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "database unavailable") from exc

    if settings.environment == "production":
        try:
            validate_temporal_transport(settings)
            if not await check_temporal_health(settings):
                raise HTTPException(503, "Temporal health check failed")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, "Temporal unreachable") from exc
    return {"status": "ready"}

async def tenant_queues(
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, int]:
    from backend.operations import queue_health

    return await queue_health(
        session, tenant_id, settings.stuck_after_seconds,
    )


async def experience_dead_letters(
    cursor: int = Query(default=0, ge=0, le=(1 << 63) - 1),
    limit: int = Query(default=50, ge=1, le=50),
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from backend.workers.dead_letters import list_projection_dead_letters

    return await list_projection_dead_letters(session, tenant_id, cursor, limit)


async def acknowledge_experience_dead_letter(
    entry_id: int,
    if_match: Annotated[str, Header()],
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
    operator_identity: str = Depends(local_operator),
) -> dict:
    from backend.workers.dead_letters import (
        DeadLetterConflict,
        acknowledge_projection_dead_letter,
    )

    if entry_id < 1 or entry_id > (1 << 63) - 1:
        raise HTTPException(422, "invalid dead-letter identifier")
    version = if_match.strip('"')
    if not version.isdecimal() or not 0 < len(version) <= 10:
        raise HTTPException(400, "If-Match must be the delivery attempt count")
    try:
        row = await acknowledge_projection_dead_letter(
            session, tenant_id, entry_id, int(version), operator_identity,
        )
    except DeadLetterConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    if row is None:
        raise HTTPException(404, "experience dead letter not found")
    return {"id": row.id, "reviewed": True, "attempts": row.attempt}


class ProjectionRedriveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Literal["STORE_RESTORED", "TRANSIENT_FIX_VERIFIED"]


async def redrive_experience_dead_letter(
    entry_id: int,
    request: ProjectionRedriveRequest,
    if_match: Annotated[str, Header()],
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
    security_admin: str = Depends(local_security_admin),
) -> dict:
    from sqlalchemy.exc import IntegrityError

    from backend.workers.dead_letters import (
        DeadLetterConflict,
        redrive_projection_dead_letter,
    )

    if not 1 <= entry_id <= (1 << 63) - 1:
        raise HTTPException(422, "invalid dead-letter identifier")
    version = if_match.strip('"')
    if not version.isdecimal() or not 0 < len(version) <= 10:
        raise HTTPException(400, "If-Match must be the delivery attempt count")
    try:
        row = await redrive_projection_dead_letter(
            session, tenant_id, entry_id, int(version),
            security_admin, request.reason,
        )
    except DeadLetterConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except IntegrityError as exc:
        # Concurrent first-writer claim resolves via a unique source index.
        raise HTTPException(409, "projection already redriven") from exc
    if row is None:
        raise HTTPException(404, "experience dead letter not found")
    return {
        "id": row.id, "source_id": entry_id,
        "state": "PENDING_PROJECTION",
    }


async def incident_command_register(
    window: Literal["1h", "24h", "7d", "all"] = "24h",
    status: str = Query(default="ALL", max_length=32),
    query: str = Query(default="", max_length=256),
    severity: Literal["ALL", "UNSET", "SEV1", "SEV2", "SEV3", "SEV4"] = "ALL",
    owner: str = Query(default="", max_length=64),
    limit: int = Query(default=50, ge=1, le=50),
    cursor: str | None = Query(default=None, max_length=150),
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.exc import SQLAlchemyError

    from backend.incident_command import incident_register

    try:
        async with asyncio.timeout(5):
            return await incident_register(session, tenant_id, window=window, status=status, query=query,
                                           severity=severity, owner=owner, limit=limit, cursor=cursor)
    except ValueError as exc:
        raise HTTPException(422, "invalid incident filters") from exc
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "incident register unavailable") from exc


async def incident_command_snapshot(
    incident_id: UUID,
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.exc import SQLAlchemyError

    from backend.incident_command import incident_command_detail

    try:
        async with asyncio.timeout(5):
            result = await incident_command_detail(session, tenant_id, incident_id)
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "incident detail unavailable") from exc
    if result is None:
        raise HTTPException(404, "incident not found")
    return result


async def update_incident_coordination(
    incident_id: UUID,
    request: CoordinationEdit,
    if_match: Annotated[str, Header()],
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
    operator: str = Depends(local_operator),
) -> dict:
    from sqlalchemy.exc import IntegrityError, SQLAlchemyError

    version = if_match.strip('"')
    if not version.isascii() or not version.isdecimal() or len(version) > 4:
        raise HTTPException(422, "If-Match must be a coordination revision")
    try:
        async with asyncio.timeout(5):
            result = await edit_coordination(session, tenant_id, incident_id, operator, int(version), request)
    except (CoordinationConflict, IntegrityError) as exc:
        raise HTTPException(409, "coordination conflict; reload before retrying") from exc
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "coordination update unavailable") from exc
    if result is None:
        raise HTTPException(404, "incident not found")
    return result


async def operational_audit(
    category: Literal["events", "coordination", "approvals", "revocations", "evidence", "outcomes"] = "events",
    window: Literal["1h", "24h", "7d"] = "24h",
    limit: int = Query(default=50, ge=1, le=50),
    cursor: str | None = Query(default=None, max_length=180),
    query: str = Query(default="", max_length=128),
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.exc import SQLAlchemyError

    from backend.operational_governance import audit_page

    try:
        async with asyncio.timeout(5):
            return await audit_page(session, tenant_id, category, window, limit, cursor=cursor, query=query)
    except ValueError as exc:
        raise HTTPException(422, "invalid audit filters or cursor") from exc
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "audit records unavailable") from exc


async def operational_attention(
    limit: int = Query(default=50, ge=1, le=50),
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.exc import SQLAlchemyError

    from backend.operational_governance import attention_page

    try:
        async with asyncio.timeout(5):
            return await attention_page(session, tenant_id, limit)
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "attention records unavailable") from exc


async def operational_sources(
    limit: int = Query(default=50, ge=1, le=50),
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.exc import SQLAlchemyError

    from backend.operational_governance import source_inventory

    try:
        async with asyncio.timeout(5):
            return await source_inventory(session, tenant_id, limit)
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "monitoring sources unavailable") from exc


async def operational_report(
    window: Literal["1h", "24h", "7d"] = "24h",
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.exc import SQLAlchemyError

    from backend.operational_governance import activity_report

    try:
        async with asyncio.timeout(5):
            return await activity_report(session, tenant_id, window)
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "activity report unavailable") from exc


async def recovery_catalog(
    _tenant_id: str = Depends(local_tenant),
) -> dict:
    from backend.investigator.baseline import RUNBOOK_REVISION
    from backend.policy.constants import INCUMBENT_POLICY_ID

    return {
        "scope": "SIMULATOR_ONLY",
        "direct_execution": False,
        "runbooks": [{
            "id": RUNBOOK_REVISION,
            "policy_id": INCUMBENT_POLICY_ID,
            "action_id": "SIMULATOR_MARK_HEALTHY",
            "approval_required": True,
            "independent_verification_required": True,
            "rollback_supported": False,
        }],
    }


def register_operations_routes(app: FastAPI) -> None:
    """Register flat routes so the structural authorization gate sees every endpoint."""
    app.add_api_route("/v1/health/ready", readiness, methods=["GET"])
    app.add_api_route("/v1/operations/queues", tenant_queues, methods=["GET"])
    app.add_api_route("/v1/operations/audit", operational_audit, methods=["GET"])
    app.add_api_route("/v1/operations/report", operational_report, methods=["GET"])
    app.add_api_route("/v1/operations/runbooks", recovery_catalog, methods=["GET"])
    app.add_api_route("/v1/operations/attention", operational_attention, methods=["GET"])
    app.add_api_route("/v1/operations/sources", operational_sources, methods=["GET"])
    app.add_api_route("/v1/operations/incidents", incident_command_register, methods=["GET"])
    app.add_api_route("/v1/operations/incidents/{incident_id}", incident_command_snapshot, methods=["GET"])
    app.add_api_route("/v1/operations/incidents/{incident_id}/coordination", update_incident_coordination, methods=["PUT"])
    app.add_api_route(
        "/v1/operations/dead-letters", experience_dead_letters, methods=["GET"],
    )
    app.add_api_route(
        "/v1/operations/dead-letters/{entry_id}/acknowledge",
        acknowledge_experience_dead_letter, methods=["POST"], status_code=202,
    )
    app.add_api_route(
        "/v1/operations/dead-letters/{entry_id}/redrive",
        redrive_experience_dead_letter, methods=["POST"], status_code=202,
    )
