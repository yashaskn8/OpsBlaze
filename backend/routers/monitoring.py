"""Authenticated read-only monitoring projection endpoint."""

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Path
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth import local_tenant
from backend.database import get_session
from backend.monitoring_store import MonitoringView, latest_summary


async def latest_monitoring_observation(
    source_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_.-]{1,64}$")],
    tenant_id: str = Depends(local_tenant),
    session: AsyncSession = Depends(get_session),
) -> MonitoringView:
    try:
        summary = await latest_summary(session, tenant_id, source_id)
    except (SQLAlchemyError, ValueError) as exc:
        raise HTTPException(503, "monitoring summary unavailable") from exc
    if summary is None:
        raise HTTPException(404, "monitoring observation not found")
    return summary


def register_monitoring_routes(app: FastAPI):
    app.add_api_route("/v1/monitoring/{source_id}/latest", latest_monitoring_observation,
                      methods=["GET"], response_model=MonitoringView)
