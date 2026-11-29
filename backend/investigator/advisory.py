
"""Optional dev-only structured model advisory; never authorizes any effect.

An incident gets at most one reserved model request. On a crash or ambiguous
provider response, deterministic investigation continues without model output.
"""

from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.budgets import current_window, reserve_model_tokens, settle_model_tokens
from backend.investigator.advisory_protocol import (
    STRUCTURED_V1, TOOLS_V2, decode_advice, request_advice,
)
from backend.investigator.advisory_protocol import MAX_OUTPUT_TOKENS as MAX_OUTPUT_TOKENS
from backend.investigator.advisory_protocol import ReadOnlyAdvice as ReadOnlyAdvice
from backend.models import Evidence, Incident, ModelAdvisory, ProbeCall, SimulatorTarget
from backend.probes.gateway import classify_evidence_freshness
from backend.settings import get_settings

log = logging.getLogger(__name__)
MAX_RESERVE_TOKENS = 512


@dataclass(frozen=True)
class AdvisoryResult:
    next_probe: str
    model_id: str
    tokens_used: int
    tokens_reserved: int


async def _has_current_unhealthy_observation(
    session: AsyncSession, tenant_id: str, incident_id: UUID, target_id: str,
) -> bool:
    evidence = await session.scalar(
        select(Evidence).join(ProbeCall, ProbeCall.evidence_id == Evidence.id)
        .join(SimulatorTarget, (SimulatorTarget.tenant_id == Evidence.tenant_id)
              & (SimulatorTarget.target_id == Evidence.target_id))
        .where(
            Evidence.tenant_id == tenant_id, Evidence.incident_id == incident_id,
            Evidence.target_id == target_id, Evidence.source == "simulator.health",
            Evidence.source_version == "simulator-v1",
            Evidence.target_version == SimulatorTarget.version, SimulatorTarget.healthy.is_(False),
            ProbeCall.incident_id == incident_id, ProbeCall.step_no == 1,
            ProbeCall.catalog_id == "simulator.health", ProbeCall.outcome == "OK",
        )
    )
    unhealthy = '{"healthy":false}'
    return (
        evidence is not None and classify_evidence_freshness(evidence) == "FRESH"
        and evidence.redacted_excerpt == unhealthy
        and evidence.sha256 == sha256(unhealthy.encode()).hexdigest()
    )


async def advise_after_unhealthy(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    incident_id: UUID,
    client=None,
    *, model_id: str | None = None, cache_only: bool = False, revision: str = STRUCTURED_V1,
) -> AdvisoryResult | None:
    settings = get_settings()
    if revision not in (STRUCTURED_V1, TOOLS_V2) or settings.environment != "development" or (
        not settings.ai_advisory_enabled and model_id is None and not cache_only
    ):
        return None
    pinned = model_id is not None
    model = model_id if pinned else settings.ai_advisory_model

    async with sessions() as session:
        async with session.begin():
            target_id = await session.scalar(select(Incident.target_id).where(
                Incident.id == incident_id, Incident.tenant_id == tenant_id,
            ).with_for_update())
            if target_id is None:
                return None
            row = await session.get(ModelAdvisory, incident_id, with_for_update=True)
            if row is not None:
                if row.tenant_id != tenant_id or (pinned and row.model_id != model):
                    return None
                if row.state == "COMPLETE" and row.next_probe in {
                    "simulator.version", "ABSTAIN"
                }:
                    return AdvisoryResult(
                        row.next_probe, row.model_id, row.tokens_used,
                        row.tokens_reserved,
                    )
                # Once an ambiguous retry falls back, late model output must not change it.
                if pinned and row.state == "RESERVED":
                    row.state = "FAILED"
                    row.reason_code = "UNCONFIRMED"
                return None
            if cache_only:
                return None
            window_start = current_window()
            enabled = settings.ai_advisory_enabled
            if enabled and not await _has_current_unhealthy_observation(session, tenant_id, incident_id, target_id):
                if pinned:
                    session.add(ModelAdvisory(
                        incident_id=incident_id, tenant_id=tenant_id, model_id=model,
                        state="SKIPPED", reason_code="CONTEXT_UNAVAILABLE",
                        tokens_reserved=0, tokens_used=0,
                    ))
                return None
            reserved = (
                enabled and settings.ai_token_limit_per_minute >= MAX_RESERVE_TOKENS
                and await reserve_model_tokens(session, tenant_id, window_start, MAX_RESERVE_TOKENS)
            )
            if not reserved:
                if pinned:
                    session.add(ModelAdvisory(
                        incident_id=incident_id, tenant_id=tenant_id, model_id=model,
                        state="SKIPPED", reason_code="BUDGET_DENIED" if enabled else "DISABLED",
                        tokens_reserved=0, tokens_used=0,
                    ))
                return None
            session.add(ModelAdvisory(
                incident_id=incident_id, tenant_id=tenant_id,
                model_id=model, state="RESERVED",
                next_probe=None, reason_code=None,
                budget_window_start=window_start,
                tokens_reserved=MAX_RESERVE_TOKENS, tokens_used=0,
            ))

    advice = None
    used = 0
    failure = "PROVIDER_UNAVAILABLE"
    try:
        if client is None:
            from openai import AsyncOpenAI

            manager = AsyncOpenAI(max_retries=0, timeout=10.0)
        else:
            manager = nullcontext(client)
        async with manager as provider:
            response = await request_advice(provider, model, revision)
            failure = "INVALID_RESPONSE"
            total = getattr(response.usage, "total_tokens", None)
            # The per-incident usage column is a PostgreSQL signed INTEGER.
            if type(total) is not int or not 0 <= total <= 2**31 - 1:
                raise ValueError("invalid provider usage")
            used = total
            if used > MAX_RESERVE_TOKENS:
                failure = "BUDGET_EXCEEDED"
                raise ValueError("provider exceeded reservation")
            advice = decode_advice(response, revision)
    except Exception:
        advice = None
        # No provider payload, raw prompt, or credential is logged.
        log.warning("AI advisory unavailable; using deterministic fallback")

    async with sessions() as session:
        async with session.begin():
            row = await session.get(ModelAdvisory, incident_id, with_for_update=True)
            if row is None or row.tenant_id != tenant_id:
                return None
            if row.state == "FAILED" and row.reason_code == "UNCONFIRMED" and row.tokens_used == 0 and used:
                # A concurrent activity selected fallback while this call was in flight.
                # Its decision is final, but received usage still belongs to this window.
                row.tokens_used = used
                await settle_model_tokens(session, tenant_id, row.budget_window_start, used)
                return None
            if row.state != "RESERVED":
                return None
            row.state = "COMPLETE" if advice is not None else "FAILED"
            row.tokens_used = used
            await settle_model_tokens(
                session, tenant_id, row.budget_window_start, used,
            )
            if advice is not None:
                row.next_probe = advice.next_probe
                row.reason_code = advice.reason_code
            else:
                row.reason_code = failure

    if advice is None:
        return None
    return AdvisoryResult(
        advice.next_probe, model,
        used, MAX_RESERVE_TOKENS,
    )
