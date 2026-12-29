"""TITAN OMEGA XIX: Genuine critical-branch qualification for backend/live_collector.py."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)

from backend.live_collector import (
    CollectorState,
    LocalOTLPMetricsReceiver,
    collect_airflow_api_observations,
    collect_gitea_observations,
    collect_host_and_network_observations,
    collect_log_file_observations,
    collector_freshness_report,
    sign_and_ingest_events,
)
from backend.security_ingest import IngestMetrics


def test_collector_state_persistence_bounds_and_freshness(tmp_path):
    st_path = tmp_path / "state.json"
    assert CollectorState.load(st_path).poll_seq == 0

    st = CollectorState(max_seen_cache=2)
    assert st.next_poll_seq() == 1
    assert st.remember("e1") is True
    assert st.remember("e1") is False
    assert st.remember("e2") is True
    assert st.remember("e3") is True
    assert st.seen_event_ids == ["e2", "e3"]
    st.log_offsets["app.log"] = 128
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    st.last_success_by_source["fresh-src"] = (now - timedelta(seconds=10)).isoformat()
    st.last_success_by_source["stale-src"] = (now - timedelta(seconds=300)).isoformat()
    st.last_success_by_source["flaky-src"] = (now - timedelta(seconds=5)).isoformat()
    st.consecutive_failures["flaky-src"] = 3
    st.save(st_path)

    loaded = CollectorState.load(st_path)
    assert loaded.poll_seq == 1 and loaded.log_offsets["app.log"] == 128
    report = collector_freshness_report(
        loaded, ["fresh-src", "stale-src", "flaky-src", "missing-src"], now=now, stale_after_seconds=120,
    )
    assert report["all_fresh"] is False
    assert report["sources"]["fresh-src"]["status"] == "FRESH"
    assert report["sources"]["stale-src"]["status"] == "STALE"
    assert report["sources"]["flaky-src"]["status"] == "STALE"
    assert report["sources"]["missing-src"]["status"] == "MISSING"


def test_log_tail_rotation_host_network_and_dedup(tmp_path, readable_proc):
    log_file = tmp_path / "app.log"
    log_file.write_text(
        "2026-12-28 INFO healthy startup\n"
        "2026-12-28 ERROR database connection refused\n"
        "2026-12-28 INFO Marking task as UP_FOR_RETRY\n"
        "2026-12-28 INFO Completed loading of configuration file\n",
        encoding="utf-8",
    )
    st = CollectorState()
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    evs, counts = collect_log_file_observations(
        {"app": log_file, "missing": tmp_path / "absent.log"},
        tenant="t1", source="log-src", state=st, now=now,
    )
    assert counts["errors"] == 1 and counts["retries"] == 1 and counts["config_changes"] == 1
    assert len(evs) == 3

    # Second poll with no new bytes emits nothing.
    evs2, counts2 = collect_log_file_observations({"app": log_file}, tenant="t1", source="log-src", state=st, now=now)
    assert evs2 == [] and counts2["lines_scanned"] == 0

    # File rotation/truncation resets offset safely to 0.
    log_file.write_text("2026-12-28 CRITICAL panic\n", encoding="utf-8")
    evs3, counts3 = collect_log_file_observations({"app": log_file}, tenant="t1", source="log-src", state=st, now=now)
    assert counts3["errors"] == 1 and len(evs3) == 1

    m_evs, n_evs, snap = collect_host_and_network_observations(
        tenant="t1", metric_source="host-m", net_source="host-n", state=st, now=now,
    )
    assert len(m_evs) == 1 and len(n_evs) == 1 and "proc" in snap and "tcp" in snap


@pytest.mark.asyncio
async def test_local_otlp_receiver_and_mocked_http_collectors(monkeypatch):
    # Real loopback OTLP HTTP/JSON receiver round-trip (zero external network).
    recv = LocalOTLPMetricsReceiver()
    port = await recv.start()
    try:
        # Keep the genuine loopback OTLP fixture independent of host proxy settings.
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            r = await client.post(
                f"http://127.0.0.1:{port}/v1/metrics",
                json={"resourceMetrics": [{"scopeMetrics": [{"metrics": [{"name": "ops.latency"}]}]}]},
            )
            assert r.status_code == 200
            # Previous fixture was unknown-only protobuf: it is an empty
            # export, not evidence of an observed metric.
            r_empty = await client.post(f"http://127.0.0.1:{port}/v1/metrics", content=b"\x08\x96\x01")
            assert r_empty.status_code == 200 and recv.received_batches == 1
            message = ExportMetricsServiceRequest()
            metric = message.resource_metrics.add().scope_metrics.add().metrics.add()
            metric.name = "ops.latency.protobuf"
            metric.gauge.data_points.add().as_double = 1.0
            r_pb = await client.post(
                f"http://127.0.0.1:{port}/v1/metrics", content=message.SerializeToString(),
                headers={"Content-Type": "application/x-protobuf"},
            )
            assert r_pb.status_code == 200
        assert recv.received_batches == 2
        assert {"ops.latency", "ops.latency.protobuf"} <= recv.metric_names
    finally:
        await recv.stop()

    # Airflow & Gitea collectors via mocked AsyncClient (zero external servers).
    orig_client = httpx.AsyncClient

    def _mock_client_factory(handler):
        def _make(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return orig_client(*args, **kwargs)

        return _make

    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    st = CollectorState()

    def _af_down(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"status": "down"})

    monkeypatch.setattr("backend.live_collector.httpx.AsyncClient", _mock_client_factory(_af_down))
    evs_down, snap_down = await collect_airflow_api_observations(
        "http://127.0.0.1:18080", tenant="t1", source="af", state=st, max_retries=0, now=now,
    )
    assert snap_down["reachable"] is False and len(evs_down) == 1 and st.consecutive_failures["af"] == 1

    def _gitea_db_fail(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/healthz":
            return httpx.Response(
                503, json={"status": "fail", "checks": {"database:ping": [{"status": "fail"}]}},
            )
        if req.url.path == "/api/v1/version":
            return httpx.Response(200, json={"version": "1.22.0"})
        return httpx.Response(200)

    monkeypatch.setattr("backend.live_collector.httpx.AsyncClient", _mock_client_factory(_gitea_db_fail))
    evs_gt, snap_gt = await collect_gitea_observations(
        "http://127.0.0.1:13000", tenant="t1", source="gt", state=st,
        webhook_url="http://127.0.0.1:13001/wh", now=now,
    )
    assert snap_gt["db_healthy"] is False and snap_gt["version"] == "1.22.0"
    assert snap_gt["webhook_healthy"] is True
    assert any(e.asset == "gitea-postgres" for e in evs_gt)

    # sign_and_ingest_events empty returns None; populated signs & forwards receipt.
    priv = Ed25519PrivateKey.generate()
    assert await sign_and_ingest_events(None, tenant="t1", source="gt", events=[], private_key=priv) is None
    ingest_mock = AsyncMock(return_value={"accepted": len(evs_gt)})
    monkeypatch.setattr("backend.live_collector.ingest_with_receipt", ingest_mock)
    receipt = await sign_and_ingest_events(
        None, tenant="t1", source="gt", events=evs_gt, private_key=priv, metrics=IngestMetrics(),
    )
    assert receipt == {"accepted": len(evs_gt)}
    await asyncio.sleep(0)
