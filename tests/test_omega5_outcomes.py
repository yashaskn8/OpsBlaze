"""The tracing boundary must reveal failures without exposing their content."""

import asyncio
from unittest.mock import Mock

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from backend import telemetry
from backend.evaluation.enriched_rca_features import extract_observed_trace_features


@pytest.fixture
def exported(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "TRACER", provider.get_tracer("local"))
    try:
        yield exporter
    finally:
        provider.shutdown()


def test_exception_escaping_a_child_is_redacted_and_does_not_fail_its_recovering_parent(
    exported,
):
    error = RuntimeError("private-canary")
    with (
        telemetry.trace_operation("opsblaze.incident.route"),
        pytest.raises(RuntimeError) as caught,
        telemetry.trace_operation("opsblaze.incident.inspect"),
    ):
        raise error
    assert caught.value is error
    child, parent = exported.get_finished_spans()
    assert child.status.status_code == StatusCode.ERROR
    assert parent.status.status_code == StatusCode.UNSET
    assert child.parent.span_id == parent.context.span_id
    assert not child.events and child.status.description is None
    assert dict(child.attributes) == {"opsblaze.component": "incident"}
    assert "private-canary" not in child.to_json()


def test_cancellation_is_not_an_application_error(exported):
    with (
        pytest.raises(asyncio.CancelledError),
        telemetry.trace_operation("opsblaze.incident.inspect"),
    ):
        raise asyncio.CancelledError()
    assert exported.get_finished_spans()[0].status.status_code == StatusCode.UNSET


def test_instrumentation_cannot_mask_original_failure(exported, monkeypatch):
    error = LookupError("original")
    setter = Mock(side_effect=RuntimeError("instrumentation"))
    with (
        pytest.raises(LookupError) as caught,
        telemetry.trace_operation("opsblaze.incident.inspect") as span,
    ):
        monkeypatch.setattr(span, "set_status", setter)
        raise error
    setter.assert_called_once_with(StatusCode.ERROR)
    assert caught.value is error


def test_explicit_otel_status_matches_existing_trace_semantics():
    statuses = [
        "STATUS_CODE_OK",
        "STATUS_CODE_ERROR",
        "STATUS_CODE_UNSET",
        2,
        "1",
        True,
        "ERROR extra",
    ]
    data = extract_observed_trace_features(
        [
            (str(i), "s", None, "worker", "request", 2, 5, status)
            for i, status in enumerate(statuses)
        ],
        inject_time=1,
    )
    assert data["status_code_coverage"] == round(2 / 7, 4)
    assert data["service_stats"]["worker"]["local_leaf_post_errors"] == 1


def test_propagation_and_a_recovered_child_can_produce_identical_observations(exported):
    """The ranking cannot certify which exception escaped a parent."""
    import random

    from backend.evaluation.failure_origin import collect_requests, rank_changed_origins
    from scripts.omega5_workload import _rows

    def window(prefix, *, changed, propagate):
        for i in range(64):
            broken = changed and i % 2 == 0
            try:
                with telemetry.trace_operation("opsblaze.incident.route"):
                    try:
                        with telemetry.trace_operation("opsblaze.incident.inspect"):
                            if broken:
                                raise LookupError
                    except LookupError:
                        if propagate:
                            raise
                    if broken:
                        raise ArithmeticError
            except (LookupError, ArithmeticError) as exc:
                assert type(exc) is (LookupError if propagate else ArithmeticError)
        return collect_requests(_rows(exported, random.Random(13), prefix, False))

    before = window("old", changed=False, propagate=False)
    propagated = window("new", changed=True, propagate=True)
    recovered = window("new", changed=True, propagate=False)
    # Timestamps differ but containment, connectivity and all outcome features coincide.
    assert len(propagated) == len(before) == 64
    assert propagated == recovered
    ranking = rank_changed_origins(before, propagated, separate_background=True)
    assert ranking == rank_changed_origins(before, recovered, separate_background=True)
    assert ranking[0][0] == "opsblaze.incident.inspect"  # Wrong for the recovered case.
