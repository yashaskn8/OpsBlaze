
"""Optional dev-only structured model advisory; never authorizes any effect.

An incident gets at most one reserved model request. On a crash or ambiguous
provider response, deterministic investigation continues without model output.
"""

import logging
from asyncio import get_running_loop, timeout
from contextlib import AsyncExitStack
from dataclasses import dataclass
from hashlib import sha256
from time import perf_counter
from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.budgets import current_window, reserve_model_tokens, settle_model_tokens
from backend.investigator.advisory_protocol import (
    MAX_OUTPUT_TOKENS as MAX_OUTPUT_TOKENS,
)
from backend.investigator.advisory_protocol import (
    STRUCTURED_V1,
    TOOLS_V2,
    advisory_request_digest,
    decode_advice,
    request_advice,
)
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


async def _current_unhealthy_observation(
    session: AsyncSession, tenant_id: str, incident_id: UUID, target_id: str,
) -> Evidence | None:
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
    if (
        evidence is not None and classify_evidence_freshness(evidence) == "FRESH"
        and evidence.redacted_excerpt == unhealthy
        and evidence.sha256 == sha256(unhealthy.encode()).hexdigest()
    ):
        return evidence
    return None


def _reported_counter(value: object) -> int | None:
    # The per-incident total is also persisted as a PostgreSQL signed INTEGER.
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


async def advise_after_unhealthy(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    incident_id: UUID,
    client=None,
    *, model_id: str | None = None, cache_only: bool = False, revision: str = STRUCTURED_V1,
    deadline_at: float | None = None,
) -> AdvisoryResult | None:
    settings = get_settings()
    if settings.inference_mode == "local_only":
        return None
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
            evidence = await _current_unhealthy_observation(session, tenant_id, incident_id, target_id) if enabled else None
            if enabled and evidence is None:
                if pinned:
                    session.add(ModelAdvisory(
                        incident_id=incident_id, tenant_id=tenant_id, model_id=model,
                        state="SKIPPED", reason_code="CONTEXT_UNAVAILABLE",
                        tokens_reserved=0, tokens_used=0,
                    ))
                return None
            reserved = (
                evidence is not None and settings.ai_token_limit_per_minute >= MAX_RESERVE_TOKENS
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
                request_metadata={
                    "provider": "openai",
                    "protocol": revision,
                    "request_sha256": advisory_request_digest(revision),
                    "context_evidence_id": str(evidence.id),
                    "context_evidence_sha256": evidence.sha256,
                    "context_evidence_source_version": evidence.source_version,
                    "context_target_version": evidence.target_version,
                    "context_truncated": False,
                    "max_output_tokens": MAX_OUTPUT_TOKENS,
                },
            ))

    advice = None
    used = input_tokens = output_tokens = None
    reported_model = None
    failure = "PROVIDER_UNAVAILABLE"
    started = perf_counter()
    try:
        remaining = 10.0 if deadline_at is None else min(10.0, deadline_at - get_running_loop().time())
        if remaining <= 0:
            raise TimeoutError
        async with AsyncExitStack() as stack, timeout(remaining):
            provider = client
            if provider is None:
                from openai import AsyncOpenAI

                transport = await stack.enter_async_context(AsyncClient(follow_redirects=False, trust_env=False))
                provider = await stack.enter_async_context(AsyncOpenAI(
                    base_url="https://api.openai.com/v1", http_client=transport,
                    max_retries=0, timeout=12.0,
                ))
            response = await request_advice(provider, model, revision)
            failure = "INVALID_RESPONSE"
            provider_model = getattr(response, "model", None)
            if isinstance(provider_model, str) and 0 < len(provider_model) <= 128:
                reported_model = sha256(provider_model.encode("utf-8")).hexdigest()
            usage = getattr(response, "usage", None)
            used = _reported_counter(getattr(usage, "total_tokens", None))
            input_tokens = _reported_counter(getattr(usage, "input_tokens", None))
            output_tokens = _reported_counter(getattr(usage, "output_tokens", None))
            if used is None:
                raise ValueError("invalid provider usage")
            if used > MAX_RESERVE_TOKENS:
                failure = "BUDGET_EXCEEDED"
                raise ValueError("provider exceeded reservation")
            advice = decode_advice(response, revision)
    except TimeoutError:
        # The advisory records a timeout without storing the exception or payload.
        advice = None
        failure = "PROVIDER_TIMEOUT"
    except Exception:
        advice = None
        # No provider payload, raw prompt, or credential is logged.
        log.warning("AI advisory unavailable; using deterministic fallback")

    metrics = {
        "latency_ms": max(0, round((perf_counter() - started) * 1000)),
        "reported_total_tokens": used,
        "reported_input_tokens": input_tokens,
        "reported_output_tokens": output_tokens,
        "reported_model_sha256": reported_model,
        "outcome": "ACCEPTED_ADVICE" if advice is not None else failure,
    }

    async with sessions() as session:
        async with session.begin():
            row = await session.get(ModelAdvisory, incident_id, with_for_update=True)
            if row is None or row.tenant_id != tenant_id:
                return None
            if row.state == "FAILED" and row.reason_code == "UNCONFIRMED" and row.response_metadata is None:
                # A concurrent activity selected fallback while this call was in flight.
                # Its decision is final, but received usage still belongs to this window.
                row.response_metadata = {**metrics, "outcome": "LATE_RESPONSE_DISCARDED"}
                row.tokens_used = used or 0
                await settle_model_tokens(session, tenant_id, row.budget_window_start, row.tokens_used)
                return None
            if row.state != "RESERVED":
                return None
            row.state = "COMPLETE" if advice is not None else "FAILED"
            row.response_metadata = metrics
            row.tokens_used = used or 0
            await settle_model_tokens(
                session, tenant_id, row.budget_window_start, row.tokens_used,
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
        used or 0, MAX_RESERVE_TOKENS,
    )
