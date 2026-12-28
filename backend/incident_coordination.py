"""Operator-defined coordination and time targets, not recovery authorization."""
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.adapters.simulator import utc
from backend.lifecycle import ACTIVE_STATES
from backend.models import Incident, IncidentCoordination


class CoordinationConflict(Exception):
    pass


class CoordinationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    severity: Literal["SEV1", "SEV2", "SEV3", "SEV4"] | None
    owner_team: str | None = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    ack_target_minutes: int | None = Field(ge=1, le=43200)
    resolve_target_minutes: int | None = Field(ge=1, le=43200)
    acknowledge: bool = False

    @model_validator(mode="after")
    def ordered_targets(self):
        if (
            (self.ack_target_minutes is not None and self.resolve_target_minutes is not None)
            and (self.ack_target_minutes > self.resolve_target_minutes)
        ):
            raise ValueError("acknowledgement target must precede resolution target")
        return self


def latest_coordination_revision():
    return (select(func.max(IncidentCoordination.revision))
            .where(IncidentCoordination.tenant_id == Incident.tenant_id,
                   IncidentCoordination.incident_id == Incident.id)
            .correlate(Incident).scalar_subquery())


def project_coordination(row, incident, observed):
    def deadline(minutes, reached):
        if minutes is None:
            return None
        due = utc(incident.created_at) + timedelta(minutes=minutes)
        if reached is not None:
            result = "MET" if utc(reached) <= due else "MISSED"
        elif incident.status_projection not in ACTIVE_STATES:
            result = "CLOSED_UNMET"
        else:
            result = "OVERDUE" if observed > due else "OPEN"
        return {"due_at": due.isoformat(), "state": result}
    if row is None:
        return {"revision": 0, "severity": None, "owner_team": None, "ack_target_minutes": None,
                "resolve_target_minutes": None, "acknowledged_at": None, "ack_target": None,
                "resolve_target": None}
    resolved = incident.phase_entered_at if incident.status_projection == "VERIFIED" else None
    return {"revision": row.revision, "severity": row.severity, "owner_team": row.owner_team,
            "ack_target_minutes": row.ack_target_minutes, "resolve_target_minutes": row.resolve_target_minutes,
            "acknowledged_at": utc(row.acknowledged_at).isoformat() if row.acknowledged_at else None,
            "ack_target": deadline(row.ack_target_minutes, row.acknowledged_at),
            "resolve_target": deadline(row.resolve_target_minutes, resolved)}


async def edit_coordination(session: AsyncSession, tenant: str, incident_id: UUID, actor: str,
                            expected_revision: int, edit: CoordinationEdit):
    if not 0 <= expected_revision <= 1000:
        raise CoordinationConflict("invalid coordination revision")
    async with session.begin():
        incident = await session.scalar(select(Incident).where(Incident.id == incident_id,
            Incident.tenant_id == tenant).with_for_update())
        if incident is None:
            return None
        if incident.status_projection not in ACTIVE_STATES:
            raise CoordinationConflict("closed incident coordination is read-only")
        previous = await session.scalar(select(IncidentCoordination).where(
            IncidentCoordination.tenant_id == tenant, IncidentCoordination.incident_id == incident_id
        ).order_by(IncidentCoordination.revision.desc()).limit(1))
        revision = previous.revision if previous else 0
        if revision != expected_revision:
            raise CoordinationConflict("coordination changed; reload before retrying")
        if revision >= 1000:
            raise CoordinationConflict("coordination history limit reached")
        now = datetime.now(UTC)
        ack = previous.acknowledged_at if previous else None
        if edit.acknowledge and ack is None:
            ack = now
        row = IncidentCoordination(tenant_id=tenant, incident_id=incident_id, revision=revision + 1,
            severity=edit.severity, owner_team=edit.owner_team, ack_target_minutes=edit.ack_target_minutes,
            resolve_target_minutes=edit.resolve_target_minutes, acknowledged_at=ack,
            changed_by=actor, changed_at=now)
        session.add(row)
        await session.flush()
        result = project_coordination(row, incident, now)
    return result
