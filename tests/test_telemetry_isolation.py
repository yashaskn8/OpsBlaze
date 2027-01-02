"""Fault injection at optional SDK boundaries using the real admission and outbox paths."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from sqlalchemy import select

from backend import telemetry
from backend.models import OutboxEntry
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.trace_identity import recorded_span_ids
from backend.workers import dispatcher


def broken():
    return RuntimeError("private-provider-diagnostic")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage", ["start", "attributes", "context", "end", "create", "add"]
)
async def test_optional_provider_fault_does_not_change_admission_or_replay(
    stage, sessions_fixture, monkeypatch, caplog
):
    tracer = MagicMock()
    manager = tracer.start_as_current_span.return_value
    span = manager.__enter__.return_value
    span.get_span_context.return_value.is_valid = False
    manager.__exit__.return_value = False
    meter = Mock()
    hooks = {
        "start": manager.__enter__,
        "attributes": span.set_attribute,
        "context": span.get_span_context,
        "end": manager.__exit__,
        "create": meter.create_counter,
        "add": meter.create_counter.return_value.add,
    }
    hooks[stage].side_effect = broken()
    monkeypatch.setattr(telemetry, "TRACER", tracer)
    monkeypatch.setattr(telemetry, "METER", meter)
    monkeypatch.setattr(telemetry, "_COUNTERS", {})
    ids = []
    for _ in range(2):
        async with sessions_fixture() as session:
            incident = await admit_incident(
                session, "tenant", "same", IncidentCreate(target_id="checkout")
            )
            ids.append(incident.id)
    assert ids[0] == ids[1]
    assert hooks[stage].called
    assert "private-provider-diagnostic" not in caplog.text
    async with sessions_fixture() as session:
        assert len((await session.scalars(select(OutboxEntry))).all()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_metric_failure_after_delivery_never_forces_redelivery(
    batch, sessions_fixture, monkeypatch
):
    async with sessions_fixture() as session:
        await admit_incident(
            session, "tenant", "x", IncidentCreate(target_id="checkout")
        )
    meter = Mock()
    meter.create_counter.return_value.add.side_effect = broken()
    monkeypatch.setattr(telemetry, "_COUNTERS", {})
    monkeypatch.setattr(telemetry, "METER", meter)
    rpc = AsyncMock()
    monkeypatch.setattr(dispatcher, "deliver_intent", rpc)
    dispatch = dispatcher.dispatch_batch if batch else dispatcher.dispatch_once
    assert await dispatch(AsyncMock(), sessions_fixture)
    rpc.assert_awaited_once()
    assert meter.create_counter.return_value.add.called
    async with sessions_fixture() as session:
        row = (await session.scalars(select(OutboxEntry))).one()
        assert row.delivered_at is not None


@pytest.mark.parametrize(
    "original", [asyncio.CancelledError(), LookupError("original")]
)
def test_exporter_exit_cannot_replace_application_exception(original, monkeypatch):
    tracer = MagicMock()
    tracer.start_as_current_span.return_value.__exit__.side_effect = broken()
    monkeypatch.setattr(telemetry, "TRACER", tracer)
    with (
        pytest.raises(type(original)) as caught,
        telemetry.trace_operation("opsblaze.incident.project"),
    ):
        raise original
    assert caught.value is original


def test_provider_failure_cannot_invent_trace_id():
    span = Mock()
    span.get_span_context.side_effect = broken()
    assert recorded_span_ids(span) is None


def test_peer_revision_recording_uses_fixed_keys_and_tolerates_provider_loss():
    span = Mock()
    telemetry.record_peer_revisions(span, "revision", target="binding")
    assert [item.args for item in span.set_attribute.call_args_list] == [
        ("opsblaze.a2a.target_revision", "binding"),
        ("opsblaze.a2a.revision", "revision"),
    ]
    span.set_attribute.side_effect = broken()
    telemetry.record_peer_revisions(span, "revision")


@pytest.mark.asyncio
async def test_failed_delivery_remains_leased_even_if_metrics_are_unavailable(
    sessions_fixture,
    monkeypatch,
):
    async with sessions_fixture() as session:
        await admit_incident(
            session, "tenant", "lease", IncidentCreate(target_id="test")
        )
    meter = Mock()
    meter.create_counter.side_effect = broken()
    monkeypatch.setattr(telemetry, "METER", meter)
    monkeypatch.setattr(telemetry, "_COUNTERS", {})
    monkeypatch.setattr(
        dispatcher, "deliver_intent", AsyncMock(side_effect=ConnectionError())
    )
    assert await dispatcher.dispatch_batch(AsyncMock(), sessions_fixture)
    async with sessions_fixture() as session:
        row = (await session.scalars(select(OutboxEntry))).one()
        assert row.delivered_at is None and row.attempt == 1
