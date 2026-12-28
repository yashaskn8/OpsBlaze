"""Authenticated read-only monitoring projection endpoint."""

from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth import local_tenant
from backend.database import get_session
from backend.monitoring_store import (
    MonitoringHistory,
    MonitoringView,
    latest_summary,
    summary_history,
)

_SESSION_DEPENDENCY = Depends(get_session)


async def latest_monitoring_observation(
    source_id: Annotated[str, Query(pattern=r"^[A-Za-z0-9_.-]{1,64}$")],
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = _SESSION_DEPENDENCY,
) -> MonitoringView:
    try:
        summary = await latest_summary(session, tenant_id, source_id)
    except (SQLAlchemyError, ValueError) as exc:
        raise HTTPException(503, "monitoring summary unavailable") from exc
    if summary is None:
        raise HTTPException(404, "monitoring observation not found")
    return summary


async def monitoring_observation_history(
    source_id: Annotated[str, Query(pattern=r"^[A-Za-z0-9_.-]{1,64}$")],
    window: Literal["1h", "24h", "7d"] = "1h",
    limit: int = Query(default=120, ge=1, le=120),
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = _SESSION_DEPENDENCY,
) -> MonitoringHistory:
    try:
        return await summary_history(session, tenant_id, source_id, window, limit=limit)
    except (SQLAlchemyError, ValueError) as exc:
        raise HTTPException(503, "monitoring history unavailable") from exc


def register_monitoring_routes(app: FastAPI):
    app.add_api_route("/v1/monitoring/latest", latest_monitoring_observation,
                      methods=["GET"], response_model=MonitoringView)
    app.add_api_route("/v1/monitoring/history", monitoring_observation_history,
                      methods=["GET"], response_model=MonitoringHistory)
