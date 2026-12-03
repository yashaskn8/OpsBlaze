"""End-to-end loopback OTLP HTTP collector tests (traces + metrics)."""

from __future__ import annotations

import gzip
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, patch

import pytest

from backend import telemetry
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings
from backend.workers.dispatcher import dispatch_once
from backend.workflows import activities


class _LoopbackOtlpCollector:
    """Thread-safe loopback OTLP/HTTP protobuf collector for isolated E2E tests."""

    def __init__(self, port: int = 0) -> None:
        self.lock = threading.Lock()
        self.status_code = 200
        self.trace_requests: list[bytes] = []
        self.metric_requests: list[bytes] = []
        self.spans: list[dict] = []
        self.metrics: list[str] = []
        metrics_pb2 = pytest.importorskip(
            "opentelemetry.proto.collector.metrics.v1.metrics_service_pb2",
            reason="requires opsblaze[observability]",
        )
        trace_pb2 = pytest.importorskip(
            "opentelemetry.proto.collector.trace.v1.trace_service_pb2",
            reason="requires opsblaze[observability]",
        )
        ExportMetricsServiceRequest = metrics_pb2.ExportMetricsServiceRequest
        ExportTraceServiceRequest = trace_pb2.ExportTraceServiceRequest
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                if self.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                with collector.lock:
                    code = collector.status_code
                    if code == 200:
                        if self.path == "/v1/traces":
                            collector.trace_requests.append(raw)
                            req = ExportTraceServiceRequest()
                            req.ParseFromString(raw)
                            for rs in req.resource_spans:
                                for ss in rs.scope_spans:
                                    for span in ss.spans:
                                        attrs = {
                                            kv.key: (
                                                kv.value.string_value
                                                or str(kv.value.int_value)
                                            )
                                            for kv in span.attributes
                                        }
                                        collector.spans.append({
                                            "name": span.name,
                                            "trace_id": span.trace_id.hex(),
                                            "span_id": span.span_id.hex(),
                                            "parent_span_id": span.parent_span_id.hex(),
                                            "attributes": attrs,
                                        })
                        elif self.path == "/v1/metrics":
                            collector.metric_requests.append(raw)
                            mreq = ExportMetricsServiceRequest()
                            mreq.ParseFromString(raw)
                            for rm in mreq.resource_metrics:
                                for sm in rm.scope_metrics:
                                    for metric in sm.metrics:
                                        collector.metrics.append(metric.name)
                self.send_response(code)
                self.send_header("Content-Type", "application/x-protobuf")
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3)


@pytest.mark.asyncio
async def test_loopback_otlp_traces_metrics_secret_hygiene_and_restart(
    sessions_fixture, monkeypatch,
):
    collector = _LoopbackOtlpCollector()
    port = collector.port
    secret_canary = "secret-bearer-token-do-not-export-9988"
    settings = Settings(
        environment="development",
        local_token=secret_canary,
        otel_traces_endpoint=f"http://127.0.0.1:{port}/v1/traces",
        otel_metrics_endpoint=f"http://127.0.0.1:{port}/v1/metrics",
        otel_sample_ratio=1.0,
    )
    monkeypatch.setattr("backend.workers.dispatcher.get_settings", lambda: settings)
    monkeypatch.setattr(activities, "get_settings", lambda: settings)
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)

    assert telemetry.initialize_tracing(settings) is True
    assert telemetry.initialize_metrics(settings) is True
    try:
        async with sessions_fixture() as session:
            incident = await admit_incident(
                session,
                "tenant-otlp",
                f"otel-key-1-{secret_canary}",
                IncidentCreate(target_id="checkout-canary"),
            )
        telemetry.record_effect_blocked("approval_expired_or_revoked")
        telemetry.record_drift_check("DRIFT")
        with patch("backend.workers.dispatcher.deliver_intent", new_callable=AsyncMock):
            assert await dispatch_once(AsyncMock(), sessions_fixture) is True
        await activities.project_incident_status("tenant-otlp", str(incident.id), "INVESTIGATING")

        assert telemetry.flush_telemetry(timeout_millis=5000) is True
        with collector.lock:
            spans = list(collector.spans)
            metric_names = set(collector.metrics)
            raw_blobs = b"".join(collector.trace_requests + collector.metric_requests)

        span_by_name = {s["name"]: s for s in spans}
        assert {
            "opsblaze.incident.admit",
            "opsblaze.outbox.deliver",
            "opsblaze.incident.project",
        } <= set(span_by_name)
        admit_span = span_by_name["opsblaze.incident.admit"]
        outbox_span = span_by_name["opsblaze.outbox.deliver"]
        proj_span = span_by_name["opsblaze.incident.project"]
        assert outbox_span["trace_id"] == admit_span["trace_id"]
        assert proj_span["trace_id"] == admit_span["trace_id"]
        assert outbox_span["parent_span_id"] == admit_span["span_id"]
        assert proj_span["parent_span_id"] == admit_span["span_id"]

        assert {
            "opsblaze.incidents.admitted",
            "opsblaze.outbox.deliveries",
            "opsblaze.effects.blocked",
            "opsblaze.ml.drift_checks",
        } <= metric_names
        assert secret_canary.encode() not in raw_blobs

        # Simulate collector 503 degradation, then hard stop & restart on same port.
        with collector.lock:
            collector.status_code = 503
        async with sessions_fixture() as session:
            second = await admit_incident(
                session, "tenant-otlp", "otel-key-503", IncidentCreate(target_id="db-primary"),
            )
        assert second.id != incident.id
        telemetry.flush_telemetry(timeout_millis=2000)

        collector.stop()
        # Connection refused does not fail admission or trace context execution.
        async with sessions_fixture() as session:
            third = await admit_incident(
                session, "tenant-otlp", "otel-key-down", IncidentCreate(target_id="db-replica"),
            )
        assert third.id != second.id

        # Bounded backpressure under >512-span burst when collector is down.
        for _ in range(700):
            with telemetry.trace_operation("opsblaze.incident.route", incident_id=third.id):
                pass

        # Restart collector on the same loopback port and verify recovery.
        restarted = _LoopbackOtlpCollector(port=port)
        try:
            async with sessions_fixture() as session:
                fourth = await admit_incident(
                    session, "tenant-otlp", "otel-key-up", IncidentCreate(target_id="api-edge"),
                )
            assert telemetry.flush_telemetry(timeout_millis=5000) is True
            with restarted.lock:
                recovered_ids = {
                    s["attributes"].get("opsblaze.incident_id")
                    for s in restarted.spans
                }
            assert str(fourth.id) in recovered_ids
        finally:
            restarted.stop()
    finally:
        telemetry.shutdown_telemetry()


def test_metrics_endpoint_validation_rejects_unapproved_urls():
    with pytest.raises(ValueError, match="approved HTTPS metrics URL"):
        telemetry.initialize_metrics(
            Settings(environment="production", otel_metrics_endpoint="http://127.0.0.1:4318/v1/metrics")
        )
    with pytest.raises(ValueError, match="approved HTTPS metrics URL"):
        telemetry.initialize_metrics(
            Settings(environment="development", otel_metrics_endpoint="http://127.0.0.1:4318/v1/traces")
        )
    assert telemetry.initialize_metrics(Settings()) is False
