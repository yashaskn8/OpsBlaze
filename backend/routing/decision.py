
"""E7 pinned simulator routes using persisted risk, freshness, and eligible memory context."""

import hashlib
import json
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.investigator.advisory import MAX_RESERVE_TOKENS
from backend.investigator.advisory_protocol import TOOLS_V2
from backend.lifecycle import UNRESOLVED_EFFECT_STATES
from backend.memory.lessons import retrieve_active_lessons
from backend.models import (
    EffectReceipt,
    Evidence,
    Incident,
    OutcomeRevision,
    PolicyAssignment,
    RouteDecision,
    SimulatorTarget,
)
from backend.policy.constants import INCUMBENT_POLICY_ID
from backend.probes.gateway import classify_evidence_freshness
from backend.probes.operational_targets import get_operational_target
from backend.settings import get_settings

ROUTER_POLICY_ID = INCUMBENT_POLICY_ID
ROUTER_VERSION = "simulator-routing-v3"
PINNED_ROUTE_VERSIONS = {"simulator-routing-v2", ROUTER_VERSION}


def pinned_runbook_strategy(decision: RouteDecision) -> Literal["ADAPTIVE", "FIXED_RUNBOOK"]:
    if (
        decision.router_version in PINNED_ROUTE_VERSIONS
        and (decision.context_features or {}).get("selected_strategy") == "FIXED_RUNBOOK"
    ):
        return "FIXED_RUNBOOK"
    return "ADAPTIVE"


async def read_route(session: AsyncSession, tenant_id: str, incident_id: UUID) -> RouteDecision | None:
    return await session.scalar(select(RouteDecision).where(
        RouteDecision.tenant_id == tenant_id, RouteDecision.incident_id == incident_id,
        RouteDecision.decision_no == 1,
    ))


async def select_route(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str, incident_id: UUID,
    *,
    strategy_mode: Literal["DEFAULT", "FIXED_RUNBOOK", "CHEAPEST_FIRST", "ADAPTIVE"] = "DEFAULT",
) -> RouteDecision | None:
    async with sessions() as session:
        async with session.begin():
            existing = await read_route(session, tenant_id, incident_id)
            if existing is not None:
                return existing
            incident = await session.scalar(
                select(Incident).where(
                    Incident.id == incident_id,
                    Incident.tenant_id == tenant_id,
                ).with_for_update()
            )
            if incident is None:
                return None
            unresolved_sq = (
                select(func.count(EffectReceipt.id))
                .where(
                    EffectReceipt.tenant_id == tenant_id,
                    EffectReceipt.target_id == incident.target_id,
                    EffectReceipt.state.in_(UNRESOLVED_EFFECT_STATES),
                )
                .scalar_subquery()
            )
            disputed_sq = (
                select(func.count(OutcomeRevision.id))
                .join(Incident, Incident.id == OutcomeRevision.incident_id)
                .where(
                    OutcomeRevision.tenant_id == tenant_id,
                    Incident.tenant_id == tenant_id,
                    Incident.target_id == incident.target_id,
                    OutcomeRevision.label == "DISPUTED",
                )
                .scalar_subquery()
            )
            latest_ev_sq = (
                select(Evidence.id)
                .where(Evidence.tenant_id == tenant_id, Evidence.incident_id == incident_id)
                .order_by(Evidence.captured_at.desc(), Evidence.id.desc())
                .limit(1)
                .scalar_subquery()
            )
            ctx_row = (
                await session.execute(
                    select(
                        RouteDecision,
                        PolicyAssignment,
                        SimulatorTarget,
                        unresolved_sq,
                        disputed_sq,
                        latest_ev_sq,
                    )
                    .select_from(Incident)
                    .outerjoin(
                        RouteDecision,
                        (RouteDecision.tenant_id == Incident.tenant_id)
                        & (RouteDecision.incident_id == Incident.id)
                        & (RouteDecision.decision_no == 1),
                    )
                    .outerjoin(
                        PolicyAssignment,
                        (PolicyAssignment.tenant_id == Incident.tenant_id)
                        & (PolicyAssignment.incident_id == Incident.id),
                    )
                    .outerjoin(
                        SimulatorTarget,
                        (SimulatorTarget.tenant_id == Incident.tenant_id)
                        & (SimulatorTarget.target_id == Incident.target_id),
                    )
                    .where(Incident.id == incident_id, Incident.tenant_id == tenant_id)
                )
            ).one()
            existing, assignment, target, unresolved_raw, disputed_raw, latest_ev_id = ctx_row
            if existing is not None:
                return existing
            unresolved_on_target = int(unresolved_raw or 0)
            disputed_on_target = int(disputed_raw or 0)
            latest_ev = await session.get(Evidence, latest_ev_id) if latest_ev_id is not None else None
            source_freshness = (
                classify_evidence_freshness(latest_ev) if latest_ev is not None else "NONE"
            )
            try:
                # Optional reads must not abort the transaction holding the route lock.
                async with session.begin_nested():
                    eligible_lessons = await retrieve_active_lessons(
                        session, tenant_id, incident.target_id, limit=4,
                    )
                eligible_memory_ids = [str(lesson.id) for lesson in eligible_lessons]
                memory_status = "VALIDATED_LESSONS" if eligible_memory_ids else "NO_MEMORY"
            except SQLAlchemyError:
                eligible_memory_ids = []
                memory_status = "MEMORY_FALLBACK_UNAVAILABLE"

            settings = get_settings()
            budget = settings.max_probe_calls_per_incident
            model = settings.ai_advisory_model.strip() if (
                settings.environment == "development" and settings.ai_advisory_enabled
            ) else ""
            model_id = None
            reservation = 0
            risk_band = (
                "ELEVATED_UNRESOLVED_EFFECT"
                if unresolved_on_target > 0
                else ("ELEVATED_DISPUTED_HISTORY" if disputed_on_target > 0 else "SIMULATOR_ONLY")
            )
            op_target = None if target is not None else get_operational_target(tenant_id, incident.target_id)
            target_kind = "operational" if op_target is not None else "simulator"
            if (
                assignment is None
                or assignment.policy_id != INCUMBENT_POLICY_ID
                or assignment.bundle_id is not None
                or assignment.rollout_id is not None
            ):
                route, reason = "HANDOFF", "POLICY_PIN_INVALID"
                cost_cap = 0
            elif target is None and op_target is None:
                route, reason = "HANDOFF", "SIMULATOR_TARGET_MISSING"
                cost_cap = 0
            elif unresolved_on_target > 0:
                route, reason = "HANDOFF", "UNRESOLVED_EFFECT_ACTIVE"
                cost_cap = 0
            elif budget < 2:
                route, reason = "HANDOFF", "PROBE_BUDGET_INSUFFICIENT"
                cost_cap = 0
            elif op_target is not None:
                route = "RUNBOOK"
                reason = (
                    "APPROVED_OPERATIONAL_FIXED_RUNBOOK"
                    if strategy_mode == "FIXED_RUNBOOK"
                    else "APPROVED_OPERATIONAL_CAUSAL"
                )
                cost_cap = budget
            elif 1 <= len(model) <= 64 and settings.ai_token_limit_per_minute >= MAX_RESERVE_TOKENS and strategy_mode in {"DEFAULT", "ADAPTIVE"}:
                cost_cap = 2
                if disputed_on_target > 0:
                    route, reason = "RUNBOOK", "DISPUTED_HISTORY_BASELINE"
                elif source_freshness not in {"NONE", "FRESH"}:
                    route, reason = "RUNBOOK", "SOURCE_REVALIDATION_BASELINE"
                elif memory_status == "MEMORY_FALLBACK_UNAVAILABLE":
                    route, reason = "RUNBOOK", "MEMORY_UNAVAILABLE_BASELINE"
                elif eligible_memory_ids:
                    route, reason = "RUNBOOK", "VALIDATED_MEMORY_BASELINE"
                else:
                    route, reason = "AGENT_NO_MEMORY", "DEVELOPMENT_READ_ONLY_ADVISORY"
                    model_id = model
                    reservation = MAX_RESERVE_TOKENS
            elif strategy_mode == "CHEAPEST_FIRST":
                route, reason = "CHEAPEST_FIRST", "APPROVED_CHEAPEST_FIRST_BASELINE"
                cost_cap = 2
            elif strategy_mode == "ADAPTIVE":
                route, reason = "ADAPTIVE", "APPROVED_SIMULATOR_ADAPTIVE"
                cost_cap = 2
            else:
                route, reason = "RUNBOOK", "APPROVED_SIMULATOR_BASELINE"
                cost_cap = 2

            selected_strategy = (
                "FIXED_RUNBOOK"
                if route == "RUNBOOK" and strategy_mode == "FIXED_RUNBOOK"
                else ("CAUSAL_OPERATIONAL" if op_target is not None and route == "RUNBOOK" else route)
            )
            context = {
                "tenant": tenant_id,
                "target": incident.target_id,
                "target_available": target is not None,
                "policy": assignment.policy_id if assignment is not None else None,
                "baseline_assignment": assignment is not None and assignment.bundle_id is None
                    and assignment.rollout_id is None,
                "risk_band": risk_band,
                "unresolved_effects_on_target": unresolved_on_target,
                "disputed_outcomes_on_target": disputed_on_target,
                "source_freshness": source_freshness,
                "memory_status": memory_status,
                "eligible_memory_count": len(eligible_memory_ids),
                "eligible_lesson_ids": eligible_memory_ids,
                "probe_limit": budget,
                "advisory_model": model,
                "tenant_token_limit": settings.ai_token_limit_per_minute,
                "router_version": ROUTER_VERSION,
                **({"advisory_protocol": TOOLS_V2} if model_id else {}),
                **(
                    {"strategy_mode": strategy_mode}
                    if strategy_mode != "DEFAULT"
                    else {}
                ),
            }
            encoded = json.dumps(context, sort_keys=True, separators=(",", ":")).encode()
            digest = hashlib.sha256(encoded).hexdigest()
            persisted_features = {
                **({"advisory_protocol": TOOLS_V2} if model_id else {}),
                "risk_band": risk_band,
                "unresolved_effects_on_target": unresolved_on_target,
                "disputed_outcomes_on_target": disputed_on_target,
                "source_freshness": source_freshness,
                "memory_status": memory_status,
                "eligible_memory_count": len(eligible_memory_ids),
                "eligible_lesson_ids": eligible_memory_ids,
                "probe_limit": budget,
                "target_available": target is not None or op_target is not None,
                "selected_strategy": selected_strategy,
                **({"target_kind": target_kind} if op_target is not None else {}),
            }
            selected = RouteDecision(
                id=uuid5(NAMESPACE_URL, f"opsblaze/route/{tenant_id}/{incident_id}/1"),
                tenant_id=tenant_id, incident_id=incident_id, decision_no=1,
                policy_id=ROUTER_POLICY_ID, context_digest=digest,
                risk_band=risk_band, route=route,
                selection_reason=reason, propensity=1,
                cost_cap_probes=cost_cap, router_version=ROUTER_VERSION,
                model_id=model_id, model_token_reservation=reservation,
                context_features=persisted_features,
            )
            session.add(selected)
        return selected
