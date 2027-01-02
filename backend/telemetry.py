"""P3 bounded OpenTelemetry spans with an explicit safe attribute allowlist.

Tracing is opt-in and diagnostic only. It never conveys plan permissions,
recorded evidence, target names, user subjects, prompts, tokens or raw errors.
"""

import logging
from contextlib import ExitStack, contextmanager, suppress
from functools import lru_cache
from urllib.parse import urlparse
from uuid import UUID

from opentelemetry import metrics, trace
from opentelemetry.context import Context

from backend.settings import Settings

TRACER = trace.get_tracer("opsblaze", schema_url="https://opentelemetry.io/schemas/1.27.0")
METER = metrics.get_meter("opsblaze", schema_url="https://opentelemetry.io/schemas/1.27.0")
_COUNTERS: dict[tuple[int, str], object] = {}

OPERATIONS = frozenset({
    "opsblaze.a2a.rpc",
    "opsblaze.a2a.investigate",
    "opsblaze.incident.admit",
    "opsblaze.outbox.deliver",
    "opsblaze.experience.capture",
    "opsblaze.outcome.observe",
    "opsblaze.incident.project",
    "opsblaze.incident.route",
    "opsblaze.incident.inspect",
    "opsblaze.incident.simulator_apply",
})

_COMPONENTS = {op: op.split(".")[1] for op in OPERATIONS}


@lru_cache(maxsize=8)
def _diagnostic_loss(stage: str) -> None:
    # Only internal stage names. Bound reporting during a provider outage.
    with suppress(Exception):
        logging.getLogger(__name__).warning("Optional telemetry failed during %s", stage)


@contextmanager
def _optional_sdk(stage: str):
    """Only wrap SDK calls. Never wrap validation, application code or cancellation."""
    with suppress(Exception):
        yield
        return
    _diagnostic_loss(stage)


@contextmanager
def trace_operation(
    operation: str, *, incident_id: UUID | None = None,
    event_id: int | None = None,
    activity_schedule_to_start_ms: int | None = None,
    parent: Context | None = None,
):
    """Emit only approved identifiers; errors are never serialized in spans."""
    if operation not in OPERATIONS:
        raise ValueError("unrecognized diagnostic operation")
    if incident_id is not None and not isinstance(incident_id, UUID):
        raise ValueError("incident trace key must be UUID")
    if event_id is not None and (type(event_id) is not int or event_id < 1):
        raise ValueError("event trace key must be a positive integer")
    if activity_schedule_to_start_ms is not None and (
        type(activity_schedule_to_start_ms) is not int or activity_schedule_to_start_ms < 0
    ):
        raise ValueError("activity scheduling delay must be nonnegative milliseconds")
    stack = ExitStack()
    span = trace.INVALID_SPAN
    try:
        with _optional_sdk("span setup"):
            active = stack.enter_context(TRACER.start_as_current_span(
                operation, context=parent, record_exception=False, set_status_on_exception=False,
            ))
            if active.is_recording():
                active.set_attribute("opsblaze.component", _COMPONENTS[operation])
                if incident_id is not None:
                    active.set_attribute("opsblaze.incident_id", str(incident_id))
                if event_id is not None:
                    active.set_attribute("opsblaze.outbox_id", event_id)
                if activity_schedule_to_start_ms is not None:
                    active.set_attribute("opsblaze.activity.schedule_to_start_ms", activity_schedule_to_start_ms)
            span = active
        try:
            yield span
        except Exception:
            # Expose only an escaping failure. No exception event, message,
            # type or stack. Unset on return does not assert business success.
            with _optional_sdk("span status"):
                span.set_status(trace.StatusCode.ERROR)
            raise
    finally:
        # Do not forward the application's exception to exporters or allow
        # an exporter to suppress it, abort an ACK, or replace cancellation.
        with _optional_sdk("span finish"):
            stack.close()


def record_peer_revisions(span, revision: str | None, *, target: str | None = None) -> None:
    with _optional_sdk("peer revision"):
        if target:
            span.set_attribute("opsblaze.a2a.target_revision", target)
        if revision:
            span.set_attribute("opsblaze.a2a.revision", revision)


_TRACER_PROVIDER = None
_METER_PROVIDER = None
_ADMIT_OUTCOMES = frozenset({"admitted", "idempotent_replay", "rate_limited", "conflict"})
_OUTBOX_KINDS = frozenset({"START_WORKFLOW", "CANCEL_WORKFLOW", "PLAN_DECIDED"})
_OUTBOX_OUTCOMES = frozenset({"ok", "deferred"})
_EFFECT_BLOCK_REASONS = frozenset({"permit_mismatch", "version_mismatch", "adapter_disabled", "approval_expired_or_revoked"})
_DRIFT_STATES = frozenset({"NO_DATA", "INSUFFICIENT_SAMPLE", "DRIFT", "NO_DRIFT_DETECTED"})


def _validate_otlp_endpoint(endpoint: str, *, suffix: str, environment: str, label: str) -> None:
    parsed = urlparse(endpoint)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment or not parsed.path.endswith(suffix)
        or not (
            parsed.scheme == "https"
            or (environment == "development" and parsed.scheme == "http" and loopback)
        )
    ):
        raise ValueError(f"OTLP endpoint must be an approved HTTPS {label} URL")


def _counter(name: str, description: str):
    meter = METER
    key = (id(meter), name)
    counter = _COUNTERS.get(key)
    if counter is None:
        counter = meter.create_counter(name, description=description)
        _COUNTERS[key] = counter
    return counter


def _increment(name: str, description: str, attributes: dict[str, str]) -> None:
    # This boundary excludes the caller's validation and business logic.
    with _optional_sdk("counter"):
        _counter(name, description).add(1, attributes)


def record_incident_admitted(outcome: str) -> None:
    label = outcome if outcome in _ADMIT_OUTCOMES else "other"
    _increment("opsblaze.incidents.admitted", "Incident admission outcomes", {"opsblaze.outcome": label})


def record_stream_listener(mode: str) -> None:
    """Record wake delivery mode without endpoints, tenant IDs, exception text or cursors."""
    label = mode if mode in {"listen", "poll_timeout", "poll_unavailable", "poll_other_database"} else "other"
    _increment("opsblaze.stream.listener_subscriptions", "PostgreSQL wake subscription outcomes",
               {"opsblaze.outcome": label})


def record_outbox_delivered(kind: str, outcome: str) -> None:
    kind_label = kind if kind in _OUTBOX_KINDS else "other"
    outcome_label = outcome if outcome in _OUTBOX_OUTCOMES else "other"
    _increment("opsblaze.outbox.deliveries", "Outbox intent delivery outcomes",
               {"opsblaze.outbox.kind": kind_label, "opsblaze.outcome": outcome_label})


def record_effect_blocked(reason: str) -> None:
    label = reason if reason in _EFFECT_BLOCK_REASONS else "other"
    _increment("opsblaze.effects.blocked", "Fail-closed blocked effect attempts", {"opsblaze.reason": label})


def record_drift_check(state: str) -> None:
    label = state if state in _DRIFT_STATES else "other"
    _increment("opsblaze.ml.drift_checks", "Shadow drift evaluations", {"opsblaze.drift.state": label})


def initialize_tracing(settings: Settings) -> bool:
    """Opt-in OTLP exporter with fail-closed endpoint validation.

    The exporter is optional until a collector is deliberately configured.
    A production collector must use HTTPS; local development may use
    loopback HTTP. This does not claim full Temporal trace propagation.
    """
    global _TRACER_PROVIDER, TRACER
    endpoint = settings.otel_traces_endpoint
    if not endpoint:
        return False
    _validate_otlp_endpoint(
        endpoint, suffix="/v1/traces", environment=settings.environment, label="traces",
    )
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    except ImportError as exc:
        raise RuntimeError(
            "install opsblaze[observability] to enable OTLP export"
        ) from exc
    provider = TracerProvider(
        resource=Resource.create({"service.name": "opsblaze"}),
        sampler=ParentBased(TraceIdRatioBased(settings.otel_sample_ratio)),
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=endpoint, timeout=3),
            max_queue_size=512,
            max_export_batch_size=64,
            schedule_delay_millis=500,
            export_timeout_millis=3000,
        ),
    )
    _TRACER_PROVIDER = provider
    TRACER = provider.get_tracer("opsblaze", schema_url="https://opentelemetry.io/schemas/1.27.0")
    trace.set_tracer_provider(provider)
    return True


def initialize_metrics(settings: Settings) -> bool:
    """Opt-in OTLP metrics exporter with fail-closed endpoint validation."""
    global _METER_PROVIDER, METER
    endpoint = settings.otel_metrics_endpoint
    if not endpoint:
        return False
    _validate_otlp_endpoint(
        endpoint, suffix="/v1/metrics", environment=settings.environment, label="metrics",
    )
    try:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
    except ImportError as exc:
        raise RuntimeError(
            "install opsblaze[observability] to enable OTLP export"
        ) from exc
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=endpoint, timeout=3),
        export_interval_millis=1000,
        export_timeout_millis=3000,
    )
    provider = MeterProvider(
        resource=Resource.create({"service.name": "opsblaze"}),
        metric_readers=[reader],
    )
    _METER_PROVIDER = provider
    METER = provider.get_meter("opsblaze", schema_url="https://opentelemetry.io/schemas/1.27.0")
    _COUNTERS.clear()
    metrics.set_meter_provider(provider)
    return True


def flush_telemetry(timeout_millis: int = 5000) -> bool:
    """Flush explicitly initialized trace/metric providers cleanly."""
    ok = True
    if _TRACER_PROVIDER is not None:
        ok = bool(_TRACER_PROVIDER.force_flush(timeout_millis=timeout_millis)) and ok
    if _METER_PROVIDER is not None:
        ok = bool(_METER_PROVIDER.force_flush(timeout_millis=timeout_millis)) and ok
    return ok


def shutdown_telemetry() -> None:
    """Shut down explicitly initialized providers and restore defaults."""
    global _TRACER_PROVIDER, _METER_PROVIDER, TRACER, METER
    if _TRACER_PROVIDER is not None:
        _TRACER_PROVIDER.shutdown()
        _TRACER_PROVIDER = None
    if _METER_PROVIDER is not None:
        _METER_PROVIDER.shutdown()
        _METER_PROVIDER = None
    _COUNTERS.clear()
    TRACER = trace.NoOpTracer()
    METER = metrics.NoOpMeter("opsblaze")
