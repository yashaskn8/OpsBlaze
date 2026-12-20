"""B4 read-only monitor: aged active phases and undelivered outbox intents."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from backend.database import get_session_maker
from backend.lifecycle import ACTIVE_STATES
from backend.lifecycle import UNRESOLVED_EFFECT_STATES as UNRESOLVED_EFFECT_STATES
from backend.models import EffectReceipt, Incident, IncidentPlan, OutboxEntry
from backend.settings import get_settings
from backend.telemetry import initialize_tracing

log = logging.getLogger(__name__)


async def scan_stuck() -> int:
    threshold = datetime.now(UTC) - timedelta(
        seconds=get_settings().stuck_after_seconds
    )
    incident_filter = (
        Incident.phase_entered_at < threshold,
        Incident.status_projection.in_(ACTIVE_STATES),
    )
    intent_filter = (
        OutboxEntry.created_at < threshold,
        OutboxEntry.delivered_at.is_(None),
        OutboxEntry.dead_lettered_at.is_(None),
    )
    effect_filter = (
        EffectReceipt.updated_at < threshold,
        EffectReceipt.state.in_(UNRESOLVED_EFFECT_STATES),
    )
    async with get_session_maker()() as session:
        incident_count = int((await session.scalar(
            select(func.count()).select_from(Incident).where(*incident_filter)
        )) or 0)
        intent_count = int((await session.scalar(
            select(func.count()).select_from(OutboxEntry).where(*intent_filter)
        )) or 0)
        effect_count = int((await session.scalar(
            select(func.count()).select_from(EffectReceipt).where(*effect_filter)
        )) or 0)
        pending_approval_query = (
            select(IncidentPlan.id, Incident.id.label("incident_id"))
            .join(Incident, Incident.id == IncidentPlan.incident_id)
            .where(
                Incident.tenant_id == IncidentPlan.tenant_id,
                Incident.status_projection == "AWAITING_APPROVAL",
                IncidentPlan.status == "PROPOSED",
                Incident.phase_entered_at < threshold,
            )
        )
        approval_count = int((await session.scalar(
            select(func.count()).select_from(pending_approval_query.subquery())
        )) or 0)
        incidents = (await session.scalars(
            select(Incident).where(*incident_filter)
            .order_by(Incident.phase_entered_at, Incident.id)
            .limit(100)
        )).all()
        intents = (await session.scalars(
            select(OutboxEntry).where(*intent_filter)
            .order_by(OutboxEntry.created_at, OutboxEntry.id)
            .limit(100)
        )).all()
        effects = (await session.scalars(
            select(EffectReceipt).where(*effect_filter)
            .order_by(EffectReceipt.updated_at, EffectReceipt.id)
            .limit(100)
        )).all()
        aged_approvals = (await session.execute(
            pending_approval_query
            .order_by(Incident.phase_entered_at, IncidentPlan.id)
            .limit(100)
        )).all()
    for incident in incidents:
        log.warning(
            "Incident exceeded phase-age threshold: incident_id=%s phase=%s",
            incident.id, incident.status_projection,
        )
    for intent in intents:
        log.warning(
            "Outbox delivery exceeded age threshold: intent_id=%s kind=%s attempt=%s",
            intent.id, intent.kind, intent.attempt,
        )
    for effect in effects:
        log.warning(
            "Unresolved effect exceeded age threshold: effect_id=%s state=%s attempt=%s",
            effect.id, effect.state, effect.attempt_count,
        )
    for plan_id, incident_id in aged_approvals:
        log.warning(
            "Pending approval exceeded age threshold: plan_id=%s incident_id=%s",
            plan_id, incident_id,
        )
    if (
        incident_count > len(incidents) or intent_count > len(intents)
        or effect_count > len(effects) or approval_count > len(aged_approvals)
    ):
        log.warning(
            "Additional aged items omitted from detailed logs: "
            "incidents=%s outbox=%s effects=%s approvals=%s",
            incident_count - len(incidents),
            intent_count - len(intents), effect_count - len(effects),
            approval_count - len(aged_approvals),
        )
    return incident_count + intent_count + effect_count


async def main() -> None:
    initialize_tracing(get_settings())
    while True:
        try:
            await scan_stuck()
        except asyncio.CancelledError:
            raise
        except Exception:
            # An unavailable DB must not silently stop the only age monitor.
            # A fresh session is opened by the next scan; no work is mutated.
            log.exception("B4 state-age scan failed; retrying next interval")
        await asyncio.sleep(30)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from backend.database import run_worker
    asyncio.run(run_worker(main))
