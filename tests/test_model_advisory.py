
from datetime import UTC
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from backend.investigator.advisory import (
    MAX_OUTPUT_TOKENS,
    ReadOnlyAdvice,
    advise_after_unhealthy,
)
from backend.models import Evidence, ModelAdvisory, ModelTokenWindow, SimulatorTarget
from backend.probes.gateway import invoke_probe
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings


class FakeResponses:
    def __init__(self, choice=None, failure=None):
        self.choice = choice
        self.failure = failure
        self.calls = 0

    async def parse(self, **kwargs):
        self.calls += 1
        assert kwargs["max_output_tokens"] == MAX_OUTPUT_TOKENS
        assert kwargs["store"] is False
        assert kwargs["text_format"] is ReadOnlyAdvice
        if self.failure is not None:
            raise self.failure
        return SimpleNamespace(
            status="completed",
            output_parsed=self.choice,
            usage=SimpleNamespace(total_tokens=37),
        )


async def observe_unhealthy(sessions, incident):
    async with sessions.begin() as session:
        session.add(SimulatorTarget(tenant_id=incident.tenant_id, target_id=incident.target_id,
                                    healthy=False, version=1, last_fence=0))
    result = await invoke_probe(sessions, incident.tenant_id, incident.id, 1, "simulator.health")
    assert result.outcome == "OK"
    return result.evidence_id


@pytest.mark.parametrize("fault", ["missing", "stale", "expired", "wrong_tenant", "bad_digest", "recovered"])
async def test_unusable_context_cannot_spend_or_call(sessions_fixture, monkeypatch, fault):
    from datetime import datetime, timedelta

    monkeypatch.setattr("backend.investigator.advisory.get_settings",
                        lambda: Settings(ai_advisory_enabled=True))
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "tenant", "context", IncidentCreate(target_id="checkout"))
    if fault != "missing":
        eid = await observe_unhealthy(sessions_fixture, incident)
        async with sessions_fixture.begin() as session:
            evidence = await session.get(Evidence, eid)
            if fault == "stale":
                evidence.observed_at = datetime.now(UTC) - timedelta(minutes=6)
            elif fault == "expired":
                evidence.validity = "EXPIRED"
            elif fault == "wrong_tenant":
                evidence.tenant_id = "another"
            elif fault == "bad_digest":
                evidence.sha256 = "0" * 64
            else:
                target = await session.get(SimulatorTarget, ("tenant", "checkout"))
                target.healthy = True
    fake = SimpleNamespace(responses=FakeResponses())
    assert await advise_after_unhealthy(sessions_fixture, "tenant", incident.id, fake, model_id="pinned") is None
    assert fake.responses.calls == 0
    async with sessions_fixture() as session:
        row = await session.get(ModelAdvisory, incident.id)
        assert (row.state, row.reason_code, row.tokens_reserved) == ("SKIPPED", "CONTEXT_UNAVAILABLE", 0)
        assert await session.scalar(select(ModelTokenWindow)) is None


@pytest.mark.asyncio
async def test_optional_advisory_is_off_by_default(sessions_fixture):
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "t", "k", IncidentCreate(target_id="checkout"))
    assert await advise_after_unhealthy(sessions_fixture, "t", incident.id) is None
    async with sessions_fixture() as session:
        assert (await session.scalars(select(ModelAdvisory))).all() == []


async def test_late_bill_settled_once_after_competing_activity_falls_back(sessions_fixture, monkeypatch):
    monkeypatch.setattr("backend.investigator.advisory.get_settings",
                        lambda: Settings(ai_advisory_enabled=True))
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "tenant", "late", IncidentCreate(target_id="checkout"))
    await observe_unhealthy(sessions_fixture, incident)

    class LateResponse(FakeResponses):
        async def parse(self, **kwargs):
            assert await advise_after_unhealthy(
                sessions_fixture, "tenant", incident.id, client, model_id="pinned",
            ) is None
            return await super().parse(**kwargs)

    client = SimpleNamespace(responses=LateResponse(
        ReadOnlyAdvice(next_probe="simulator.version", reason_code="NEED_VERSION"),
    ))
    for _ in range(2):
        assert await advise_after_unhealthy(
            sessions_fixture, "tenant", incident.id, client, model_id="pinned",
        ) is None
    assert client.responses.calls == 1
    async with sessions_fixture() as session:
        row = await session.get(ModelAdvisory, incident.id)
        assert (row.state, row.reason_code, row.next_probe, row.tokens_used) == ("FAILED", "UNCONFIRMED", None, 37)
        assert row.response_metadata["outcome"] == "LATE_RESPONSE_DISCARDED"
        assert row.response_metadata["reported_total_tokens"] == 37
        window = await session.get(ModelTokenWindow, ("tenant", row.budget_window_start))
        assert (window.reserved_tokens, window.used_tokens) == (512, 37)


async def test_above_reservation_usage_is_recorded_and_blocks_further_spend(sessions_fixture, monkeypatch):
    from backend.budgets import current_window

    settings = Settings(ai_advisory_enabled=True, ai_token_limit_per_minute=1024)
    window = current_window()
    monkeypatch.setattr("backend.investigator.advisory.current_window", lambda: window)
    monkeypatch.setattr("backend.investigator.advisory.get_settings", lambda: settings)
    monkeypatch.setattr("backend.budgets.get_settings", lambda: settings)

    class OverBudget(FakeResponses):
        async def parse(self, **kwargs):
            response = await super().parse(**kwargs)
            response.usage.total_tokens = 12000
            return response

    client = SimpleNamespace(responses=OverBudget(
        ReadOnlyAdvice(next_probe="simulator.version", reason_code="NEED_VERSION"),
    ))
    for target, expected in (("one", "BUDGET_EXCEEDED"), ("two", "BUDGET_DENIED")):
        async with sessions_fixture() as session:
            incident = await admit_incident(session, "tenant", target, IncidentCreate(target_id=target))
        await observe_unhealthy(sessions_fixture, incident)
        assert await advise_after_unhealthy(sessions_fixture, "tenant", incident.id, client, model_id="pinned") is None
        async with sessions_fixture() as session:
            row = await session.get(ModelAdvisory, incident.id)
            assert row.reason_code == expected and row.next_probe is None
            assert row.tokens_used == (12000 if target == "one" else 0)
    assert client.responses.calls == 1


@pytest.mark.asyncio
async def test_model_choice_is_scoped_cached_and_read_only(sessions_fixture, monkeypatch):
    monkeypatch.setattr(
        "backend.investigator.advisory.get_settings",
        lambda: Settings(ai_advisory_enabled=True, ai_advisory_model="test-model"),
    )
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "t", "k", IncidentCreate(target_id="checkout"))
    fake = SimpleNamespace(responses=FakeResponses(ReadOnlyAdvice(
        next_probe="simulator.version", reason_code="NEED_VERSION",
    )))
    await observe_unhealthy(sessions_fixture, incident)
    chosen = await advise_after_unhealthy(sessions_fixture, "t", incident.id, fake)
    assert chosen.next_probe == "simulator.version"
    assert chosen.tokens_used == 37
    assert chosen.tokens_reserved == 512
    assert await advise_after_unhealthy(sessions_fixture, "t", incident.id, fake) == chosen
    assert fake.responses.calls == 1
    assert await advise_after_unhealthy(sessions_fixture, "other", incident.id, fake) is None


@pytest.mark.asyncio
async def test_model_failure_has_no_blind_retries(sessions_fixture, monkeypatch):
    monkeypatch.setattr(
        "backend.investigator.advisory.get_settings",
        lambda: Settings(ai_advisory_enabled=True, ai_advisory_model="test-model"),
    )
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "t", "k", IncidentCreate(target_id="checkout"))
    fake = SimpleNamespace(responses=FakeResponses(failure=RuntimeError("service offline")))
    await observe_unhealthy(sessions_fixture, incident)
    assert await advise_after_unhealthy(sessions_fixture, "t", incident.id, fake) is None
    assert await advise_after_unhealthy(sessions_fixture, "t", incident.id, fake) is None
    assert fake.responses.calls == 1
    async with sessions_fixture() as session:
        row = await session.get(ModelAdvisory, incident.id)
        assert row.state == "FAILED"
        assert row.request_metadata["provider"] == "openai"
        assert row.request_metadata["protocol"] == "advisory-readonly-v1"
        assert len(row.request_metadata["request_sha256"]) == 64
        assert row.request_metadata["context_evidence_id"]
        evidence = await session.get(Evidence, UUID(row.request_metadata["context_evidence_id"]))
        assert row.request_metadata["context_evidence_sha256"] == evidence.sha256
        assert row.request_metadata["context_evidence_source_version"] == evidence.source_version
        assert row.request_metadata["context_target_version"] == evidence.target_version
        assert row.request_metadata["context_truncated"] is False
        assert row.response_metadata["latency_ms"] >= 0
        assert row.response_metadata["reported_total_tokens"] is None
        assert row.response_metadata["outcome"] == "PROVIDER_UNAVAILABLE"
        assert "service offline" not in repr(row.response_metadata)


async def test_model_timeout_remains_unknown_spend_and_uses_fallback(sessions_fixture, monkeypatch):
    monkeypatch.setattr("backend.investigator.advisory.get_settings", lambda: Settings(ai_advisory_enabled=True))
    async with sessions_fixture() as session:
        incident = await admit_incident(session, "timed", "attempt", IncidentCreate(target_id="checkout"))
    await observe_unhealthy(sessions_fixture, incident)
    fake = SimpleNamespace(responses=FakeResponses(failure=TimeoutError("fixture timeout")))
    assert await advise_after_unhealthy(sessions_fixture, "timed", incident.id, fake) is None
    assert await advise_after_unhealthy(sessions_fixture, "timed", incident.id, fake) is None
    assert fake.responses.calls == 1
    async with sessions_fixture() as session:
        row = await session.get(ModelAdvisory, incident.id)
        assert row.reason_code == row.response_metadata["outcome"] == "PROVIDER_TIMEOUT"
        assert row.response_metadata["reported_total_tokens"] is None
        assert row.tokens_reserved == 512 and row.tokens_used == 0


@pytest.mark.asyncio
async def test_tenant_budget_limits_actual_provider_calls(sessions_fixture, monkeypatch):
    monkeypatch.setattr(
        "backend.investigator.advisory.get_settings",
        lambda: Settings(
            ai_advisory_enabled=True, ai_advisory_model="test-model",
        ),
    )
    monkeypatch.setattr(
        "backend.budgets.get_settings",
        lambda: Settings(ai_token_limit_per_minute=512),
    )
    async with sessions_fixture() as session:
        first = await admit_incident(
            session, "t", "first", IncidentCreate(target_id="checkout")
        )
    async with sessions_fixture() as session:
        second = await admit_incident(
            session, "t", "second", IncidentCreate(target_id="billing")
        )
    fake = SimpleNamespace(responses=FakeResponses(ReadOnlyAdvice(
        next_probe="simulator.version", reason_code="NEED_VERSION",
    )))
    await observe_unhealthy(sessions_fixture, first)
    await observe_unhealthy(sessions_fixture, second)
    assert await advise_after_unhealthy(
        sessions_fixture, "t", first.id, fake
    ) is not None
    assert await advise_after_unhealthy(
        sessions_fixture, "t", second.id, fake
    ) is None
    assert fake.responses.calls == 1
    async with sessions_fixture() as session:
        window = await session.scalar(select(ModelTokenWindow))
        assert window.reserved_tokens == 512
        assert window.used_tokens == 37
        assert (await session.get(ModelAdvisory, second.id)) is None


@pytest.mark.asyncio
async def test_advisory_budget_and_structured_contract_survive_session_restart(
    sessions_fixture, monkeypatch,
):
    from pydantic import ValidationError

    monkeypatch.setattr(
        "backend.investigator.advisory.get_settings",
        lambda: Settings(ai_advisory_enabled=True, ai_advisory_model="test-model"),
    )
    async with sessions_fixture() as session:
        incident = await admit_incident(
            session, "t-restart", "k-restart", IncidentCreate(target_id="checkout")
        )
    # Invalid / unallowlisted choice or inconsistent reason code must fail validation.
    with pytest.raises(ValidationError):
        ReadOnlyAdvice.model_validate({"next_probe": "shell.exec", "reason_code": "NEED_VERSION"})
    bad = SimpleNamespace(responses=FakeResponses(
        SimpleNamespace(next_probe="ABSTAIN", reason_code="NEED_VERSION")
    ))
    await observe_unhealthy(sessions_fixture, incident)
    assert await advise_after_unhealthy(sessions_fixture, "t-restart", incident.id, bad) is None
    # Verify failed reservation state persists across a fresh session without re-calling provider.
    async with sessions_fixture() as session:
        row = await session.get(ModelAdvisory, incident.id)
        assert row is not None and row.state == "FAILED" and row.tokens_reserved == 512
    assert await advise_after_unhealthy(sessions_fixture, "t-restart", incident.id, bad) is None
    assert bad.responses.calls == 1


@pytest.mark.asyncio
async def test_b4_concurrent_budget_cap_exhaustion_and_fresh_sessionmaker_restart(
    sessions_fixture, monkeypatch,
):
    await assert_durable_budget_limit(sessions_fixture, monkeypatch)


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_native_b4_budget_reservations_survive_competing_transactions(native_sessions_fixture, monkeypatch):
    await assert_durable_budget_limit(native_sessions_fixture, monkeypatch)


async def assert_durable_budget_limit(sessions, monkeypatch):
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.budgets import current_window, reserve_model_tokens

    monkeypatch.setattr(
        "backend.budgets.get_settings",
        lambda: Settings(ai_token_limit_per_minute=1024),
    )
    window = current_window()
    tenant = uuid4().hex

    async def attempt_reserve() -> bool:
        async with sessions() as session:
            async with session.begin():
                return await reserve_model_tokens(session, tenant, window, 512)

    outcomes = await asyncio.gather(*(attempt_reserve() for _ in range(4)))
    assert outcomes.count(True) == 2
    assert outcomes.count(False) == 2

    # Simulate process restart with a freshly constructed sessionmaker on the same DB.
    restarted = async_sessionmaker(
        sessions.kw["bind"], class_=AsyncSession, expire_on_commit=False,
    )
    async with restarted() as session:
        async with session.begin():
            assert await reserve_model_tokens(session, tenant, window, 512) is False
        row = await session.get(ModelTokenWindow, (tenant, window))
        assert row is not None and row.reserved_tokens == 1024
