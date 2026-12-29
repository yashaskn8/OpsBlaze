"""Regression tests for Phase 5 continuous read-only live telemetry collector."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.live_collector import (
    CollectorState,
    LocalOTLPMetricsReceiver,
    collect_airflow_api_observations,
    collect_host_and_network_observations,
    collect_log_file_observations,
    collector_freshness_report,
)
from backend.security_analytics import analyze
from backend.security_connectors import sign_events_batch
from backend.security_ingest import decode
from backend.security_rca import graph_pin


@pytest.mark.asyncio
async def test_collector_state_restart_recovery_log_tail_and_freshness(tmp_path: Path) -> None:
    log_path = tmp_path / "scheduler.log"
    log_path.write_text(
        "2026-04-01T12:00:00Z INFO healthy start\n"
        "2026-04-01T12:00:01Z ERROR OperationalError database timeout\n"
        "2026-04-01T12:00:02Z WARNING Marking task as UP_FOR_RETRY\n"
        "2026-04-01T12:00:03Z INFO AirflowConfig reload version=2\n",
        encoding="utf-8",
    )
    state_path = tmp_path / "collector_state.json"
    state = CollectorState()
    now = datetime(2026, 4, 1, 12, 1, 0, tzinfo=UTC)

    evs1, cnt1 = collect_log_file_observations(
        {"airflow-scheduler": log_path}, tenant="t-af", source="af-logs", state=state, now=now,
    )
    assert cnt1["errors"] == 1 and cnt1["retries"] == 1 and cnt1["config_changes"] == 1
    assert len(evs1) == 3

    # Persist state and simulate collector restart -> MUST NOT duplicate previously tailed events!
    state.save(state_path)
    restarted = CollectorState.load(state_path)
    evs2, cnt2 = collect_log_file_observations(
        {"airflow-scheduler": log_path}, tenant="t-af", source="af-logs", state=restarted, now=now + timedelta(seconds=5),
    )
    assert len(evs2) == 0 and cnt2["lines_scanned"] == 0

    # Append a new error after restart -> picked up cleanly from byte offset
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write("2026-04-01T12:01:10Z CRITICAL worker crashed\n")
    evs3, cnt3 = collect_log_file_observations(
        {"airflow-scheduler": log_path}, tenant="t-af", source="af-logs", state=restarted, now=now + timedelta(seconds=10),
    )
    assert len(evs3) == 1 and cnt3["errors"] == 1

    # Freshness report explicitly flags missing & stale sources
    fresh = collector_freshness_report(
        restarted, ["af-logs", "af-pg"], now=now + timedelta(seconds=20), stale_after_seconds=60,
    )
    assert fresh["all_fresh"] is False
    assert fresh["missing_or_stale_sources"] == ["af-pg"]
    assert fresh["sources"]["af-logs"]["status"] == "FRESH"
    assert fresh["sources"]["af-pg"]["status"] == "MISSING"


@pytest.mark.asyncio
async def test_otlp_receiver_and_live_airflow_api_collection_roundtrip(readable_proc) -> None:
    # 1. Start genuine local OTLP HTTP/JSON metrics receiver and send a real OTLP payload
    rx = LocalOTLPMetricsReceiver(host="127.0.0.1", port=0)
    port = await rx.start()
    try:
        # This request is to the disposable loopback receiver, never an ambient proxy.
        async with httpx.AsyncClient(trust_env=False) as client:
            r = await client.post(
                f"http://127.0.0.1:{port}/v1/metrics",
                json={"resourceMetrics": [{"scopeMetrics": [{"metrics": [{"name": "airflow.scheduler.heartbeat"}]}]}]},
            )
            assert r.status_code == 200
        assert rx.received_batches == 1
        assert "airflow.scheduler.heartbeat" in rx.metric_names
    finally:
        await rx.stop()

    # 2. Spin up a tiny disposable HTTP server simulating Airflow /health, /api/v1/pools, /api/v1/dags/~/dagRuns
    async def _mock_airflow(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        req = await reader.readuntil(b"\r\n\r\n")
        path = req.decode("latin1").splitlines()[0].split()[1]
        if path.startswith("/health"):
            body = json.dumps({"metadatabase": {"status": "healthy"}, "scheduler": {"status": "unhealthy"}}).encode()
        elif path.startswith("/api/v1/pools"):
            body = json.dumps({"pools": [{"name": "default", "queued_slots": 2, "running_slots": 1, "open_slots": 125}], "total_entries": 1}).encode()
        else:
            body = json.dumps({"dag_runs": [{"dag_id": "etl", "dag_run_id": "r1", "state": "failed", "start_date": "2026-04-01T12:00:00Z", "end_date": "2026-04-01T12:00:04Z"}]}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(_mock_airflow, "127.0.0.1", 0)
    af_port = int(srv.sockets[0].getsockname()[1])
    try:
        state = CollectorState()
        now = datetime(2026, 4, 1, 12, 1, 0, tzinfo=UTC)
        evs, snap = await collect_airflow_api_observations(
            f"http://127.0.0.1:{af_port}", tenant="t-af", source="af-api", state=state, now=now,
        )
        assert snap["reachable"] is True
        assert snap["scheduler_status"] == "unhealthy"
        assert snap["failed_runs"] == 1
        assert len(evs) >= 3

        # Sign, verify through OpsBlaze security_ingest.decode, and run OpsBlaze analyze()
        key = Ed25519PrivateKey.generate()
        raw = sign_events_batch(evs, key)
        scope = {
            "tenant": "t-af", "source": "af-api", "kind": "metric",
            "assets": frozenset({"airflow-api", "airflow-scheduler", "airflow-worker", "airflow-postgres"}),
            "public_key": key.public_key().public_bytes_raw(),
        }
        decoded = decode(raw, scope, now + timedelta(seconds=5))
        assert len(decoded) == len(evs)

        edges = [("airflow-scheduler", "airflow-worker"), ("airflow-api", "airflow-postgres")]
        aligned_end = datetime(2026, 4, 1, 12, 5, 0, tzinfo=UTC)
        res = analyze(evs, "t-af", aligned_end, graph={"edges": edges, "expected_pin": graph_pin("t-af", edges)})
        assert res["category_counts"].get("confirmed_security_incident", 0) == 0
        assert res["category_counts"].get("operational_failure", 0) >= 1
    finally:
        srv.close()
        await srv.wait_closed()

    # 3. Host/network collector returns bounded pseudonymous observations
    m_evs, n_evs, h_snap = collect_host_and_network_observations(
        tenant="t-af", metric_source="af-api", net_source="af-net", state=CollectorState(), now=datetime(2026, 4, 1, 12, 2, 0, tzinfo=UTC),
    )
    assert len(m_evs) == 1 and len(n_evs) == 1
    assert "127.0.0.1" not in n_evs[0].peer
    assert "proc" in h_snap and "tcp" in h_snap


def test_benign_info_logs_and_single_transient_load_spike_do_not_false_alarm(tmp_path: Path, monkeypatch) -> None:
    # Benign INFO log mentioning 'Exception' or 'error' MUST NOT trigger an operational error!
    log_path = tmp_path / "scheduler.log"
    log_path.write_text(
        "2026-04-01T12:00:00Z INFO - Task finished with Exception=None and 0 errors\n"
        "2026-04-01T12:00:01Z INFO - DAG file processed successfully\n",
        encoding="utf-8",
    )
    state = CollectorState()
    now = datetime(2026, 4, 1, 12, 1, 0, tzinfo=UTC)
    evs, cnt = collect_log_file_observations(
        {"airflow-scheduler": log_path}, tenant="t-af", source="af-logs", state=state, now=now,
    )
    assert cnt["errors"] == 0 and len(evs) == 0
    # Idle healthy log file MUST still mark source fresh!
    assert "af-logs" in state.last_success_by_source

    # Single-poll high loadavg spike (benign concurrent task burst) MUST NOT emit saturation;
    # two consecutive high-load polls MUST emit saturation!
    monkeypatch.setattr(
        "backend.live_collector._read_proc_metrics",
        lambda _pids=None: {"cpu_ratio": 0.98, "memory_ratio": 0.25, "rss_bytes": 1000.0, "procs": 2.0},
    )
    m1, _, _ = collect_host_and_network_observations(
        tenant="t-af", metric_source="af-api", net_source="af-net", state=state, now=now,
    )
    assert m1[0].action == "recovery"
    m2, _, _ = collect_host_and_network_observations(
        tenant="t-af", metric_source="af-api", net_source="af-net", state=state, now=now + timedelta(seconds=5),
    )
    assert m2[0].action == "saturation"


def test_strict_airflow_adjudication_rejects_weak_evidence() -> None:
    from scripts.qualify_live_airflow import adjudicate_scenario_strict

    empty_analysis = {"category_counts": {}, "reports": [], "rca": {"ranked": [], "independent_incidents": []}, "incident_correlation": {"incident_count": 0}}
    fresh_ok = {"all_fresh": True, "missing_or_stale_sources": []}
    fresh_gap = {"all_fresh": False, "missing_or_stale_sources": ["af-logs"]}

    # Retry scenario MUST fail without genuine retried_tasks >= 1
    v_retry = adjudicate_scenario_strict(
        {"expected_class": "operational_retry_or_recovery", "expected_root": "airflow-worker"},
        empty_analysis, fresh_ok, api_snapshot={"retried_tasks": 0}, dag_run_state="success",
    )
    assert v_retry["passed"] is False and v_retry["adjudication"] == "missed_retry_evidence"

    # Config-change scenario MUST fail without explicit 'unusual_config_change' signal
    v_cfg = adjudicate_scenario_strict(
        {"expected_class": "config_change"}, empty_analysis, fresh_ok,
    )
    assert v_cfg["passed"] is False and v_cfg["adjudication"] == "missed_config_change"

    # Monitoring-gap scenario MUST verify BOTH outage gap AND recovery
    v_gap_fail = adjudicate_scenario_strict(
        {"expected_class": "monitoring_gap_and_recovery"}, empty_analysis, fresh_ok, outage_freshness=fresh_ok,
    )
    assert v_gap_fail["passed"] is False
    v_gap_ok = adjudicate_scenario_strict(
        {"expected_class": "monitoring_gap_and_recovery"}, empty_analysis, fresh_ok, outage_freshness=fresh_gap,
    )
    assert v_gap_ok["passed"] is True

    # Multi-incident scenario MUST reject a single merged incident!
    single_inc = {
        "category_counts": {"operational_failure": 2},
        "reports": [],
        "rca": {"ranked": [{"service": "airflow-scheduler"}], "independent_incidents": [{"incident_index": 1}]},
        "incident_correlation": {"incident_count": 1},
    }
    v_multi_fail = adjudicate_scenario_strict(
        {"expected_class": "multi_incident", "expected_root": "airflow-scheduler", "min_distinct_incidents": 2},
        single_inc, fresh_ok,
    )
    assert v_multi_fail["passed"] is False and v_multi_fail["adjudication"] == "failed_multi_incident_separation"


def test_prometheus_reload_log_and_strict_adjudication(tmp_path: Path) -> None:
    from scripts.qualify_live_prometheus import adjudicate_prometheus_scenario

    prom_log = tmp_path / "prometheus.log"
    prom_log.write_text(
        'ts=2026-12-22T07:00:00Z caller=main.go:1182 level=info msg="Completed loading of configuration file" filename=prometheus.yml\n',
        encoding="utf-8",
    )
    st = CollectorState()
    evs, counts = collect_log_file_observations(
        {"prometheus-server": prom_log}, tenant="t-prom", source="prom-logs", state=st,
    )
    assert counts["config_changes"] == 1
    assert evs[0].action == "config_change"

    fresh_ok = {"all_fresh": True, "missing_or_stale_sources": []}
    empty = {"category_counts": {}, "reports": [], "rca": {"ranked": []}, "incident_correlation": {"incidents": []}}
    assert adjudicate_prometheus_scenario({"expected_class": "config_change"}, empty, fresh_ok)["passed"] is False
    cfg_an = {**empty, "reports": [{"signals": ["unusual_config_change"]}]}
    assert adjudicate_prometheus_scenario({"expected_class": "config_change"}, cfg_an, fresh_ok)["passed"] is True
    assert adjudicate_prometheus_scenario(
        {"expected_class": "operational_failure", "expected_root": "prom-app-target"},
        {**empty, "category_counts": {"operational_failure": 1}, "rca": {"ranked": [{"service": "prom-app-target"}]}},
        fresh_ok,
    )["passed"] is True


def test_five_minute_boundary_event_alignment_preserves_disjoint_multi_incident() -> None:
    """Regression for V084_multi_disjoint_var3: crossing a 5-min UTC boundary must not strand events."""
    from backend.security_analytics import analyze
    from backend.security_ingest import SecurityEventV2
    from backend.security_rca import graph_pin
    from scripts.qualify_live_airflow import (
        AIRFLOW_EDGES,
        _align_window_end,
        adjudicate_scenario_strict,
    )

    obs = datetime(2026, 12, 22, 7, 34, 59, tzinfo=UTC)
    tenant = "t-boundary"
    evs = [
        SecurityEventV2(
            version=2, tenant=tenant, source="af-logs", event_id="b-err-1",
            asset="airflow-batch-runner", kind="log", observed=obs,
            action="error", outcome="failure",
        ),
        SecurityEventV2(
            version=2, tenant=tenant, source="af-api", event_id="s-err-1",
            asset="airflow-scheduler", kind="metric", observed=obs,
            action="degradation", outcome="failure", error_rate=1.0,
        ),
    ]
    g_pin = graph_pin(tenant, AIRFLOW_EDGES)
    win_end = _align_window_end(max(e.observed for e in evs))
    assert win_end == datetime(2026, 12, 22, 7, 35, 0, tzinfo=UTC)
    analysis = analyze(evs, tenant, win_end, graph={"edges": AIRFLOW_EDGES, "expected_pin": g_pin})
    verdict = adjudicate_scenario_strict(
        {"expected_class": "multi_incident", "expected_root": "airflow-scheduler", "min_distinct_incidents": 2},
        analysis,
        {"all_fresh": True, "missing_or_stale_sources": []},
    )
    assert verdict["passed"] is True
    assert verdict["distinct_incidents"] == 2


def test_host_and_network_collector_updates_both_metric_and_net_freshness(readable_proc) -> None:
    """Regression for OMEGA7-Gitea F01: distinct metric_source and net_source must both report FRESH."""
    now = datetime(2026, 12, 22, 11, 0, 0, tzinfo=UTC)
    state = CollectorState()
    m_ev, n_ev, _ = collect_host_and_network_observations(
        tenant="t-fresh",
        metric_source="app-host",
        net_source="app-net",
        state=state,
        metric_asset="app-server",
        net_asset="app-server",
        peer_asset="app-postgres",
        now=now,
    )
    assert len(m_ev) == 1
    assert len(n_ev) == 1
    fresh = collector_freshness_report(state, ["app-host", "app-net"], now=now)
    assert fresh["all_fresh"] is True
    assert fresh["missing_or_stale_sources"] == []


def test_subsecond_consecutive_polls_never_drop_observations(tmp_path: Path, readable_proc) -> None:
    """Regression for OMEGA7-Gitea F02: two consecutive live polls in the same UTC second keep distinct IDs."""
    now = datetime(2026, 12, 22, 11, 5, 0, tzinfo=UTC)
    state = CollectorState()
    m1, n1, _ = collect_host_and_network_observations(
        tenant="t-seq", metric_source="app-host", net_source="app-net",
        state=state, metric_asset="app-server", net_asset="app-server",
        peer_asset="app-postgres", now=now,
    )
    m2, n2, _ = collect_host_and_network_observations(
        tenant="t-seq", metric_source="app-host", net_source="app-net",
        state=state, metric_asset="app-server", net_asset="app-server",
        peer_asset="app-postgres", now=now,
    )
    assert len(m1) == 1 and len(m2) == 1 and m1[0].event_id != m2[0].event_id
    assert len(n1) == 1 and len(n2) == 1 and n1[0].event_id != n2[0].event_id
    st_file = tmp_path / "state.json"
    state.save(st_file)
    reloaded = CollectorState.load(st_file)
    assert reloaded.poll_seq == 2


def test_proxy_collectors_skip_downstream_blame_when_control_plane_db_unhealthy() -> None:
    """Regression for OMEGA7-Grafana F03: server DB outage must not blame healthy proxied datasources."""
    import asyncio

    from backend.live_collector import collect_grafana_observations
    from backend.security_rca import graph_pin, rank

    async def _run() -> None:
        async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            raw = await reader.read(2048)
            line = raw.decode("utf-8", errors="ignore").splitlines()[0] if raw else ""
            path = line.split(" ")[1] if len(line.split(" ")) > 1 else "/"
            if path == "/api/health":
                body = b'{"database":"failing","version":"13.4.0"}'
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" + body)
            else:
                body = b'{"message":"db lookup failed"}'
                writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" + body)
            await writer.drain()
            writer.close()

        srv = await asyncio.start_server(_handler, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            now = datetime(2026, 12, 22, 11, 10, 0, tzinfo=UTC)
            st = CollectorState()
            evs, snap = await collect_grafana_observations(
                f"http://127.0.0.1:{port}",
                tenant="t-gf",
                source="grafana-api",
                state=st,
                datasource_uids={"grafana-primary-ds": "u1", "grafana-aux-ds": "u2"},
                now=now,
            )
            assert snap.get("datasources_skipped_reason") == "server_or_database_unhealthy"
            assert {e.asset for e in evs} == {"grafana-postgres", "grafana-server"}
            edges = [("grafana-server", "grafana-postgres"), ("grafana-server", "grafana-primary-ds"), ("grafana-server", "grafana-aux-ds")]
            rca = rank(evs, tenant="t-gf", until=now + timedelta(seconds=1), edges=edges, expected_pin=graph_pin("t-gf", edges))
            assert rca["ranked"][0]["service"] == "grafana-postgres"
        finally:
            srv.close()
            await srv.wait_closed()

        # Also verify Grafana v13 cached /api/health="ok" while DB-backed /api/org returns 500
        async def _cached_health_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            raw = await reader.read(2048)
            line = raw.decode("utf-8", errors="ignore").splitlines()[0] if raw else ""
            path = line.split(" ")[1] if len(line.split(" ")) > 1 else "/"
            if path == "/api/health":
                body = b'{"database":"ok","version":"13.4.0"}'
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" + body)
            else:
                body = b'{"message":"database connection refused"}'
                writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" + body)
            await writer.drain()
            writer.close()

        srv2 = await asyncio.start_server(_cached_health_handler, "127.0.0.1", 0)
        port2 = srv2.sockets[0].getsockname()[1]
        try:
            now2 = datetime(2026, 12, 22, 11, 11, 0, tzinfo=UTC)
            st2 = CollectorState()
            evs2, snap2 = await collect_grafana_observations(
                f"http://127.0.0.1:{port2}",
                tenant="t-gf",
                source="grafana-api",
                state=st2,
                auth=("admin", "testpass"),
                datasource_uids={"grafana-primary-ds": "u1", "grafana-aux-ds": "u2"},
                now=now2,
            )
            assert snap2["database_status"] == "failing"
            assert snap2.get("datasources_skipped_reason") == "server_or_database_unhealthy"
            assert {e.asset for e in evs2} == {"grafana-postgres", "grafana-server"}
            rca2 = rank(evs2, tenant="t-gf", until=now2 + timedelta(seconds=1), edges=edges, expected_pin=graph_pin("t-gf", edges))
            assert rca2["ranked"][0]["service"] == "grafana-postgres"
        finally:
            srv2.close()
            await srv2.wait_closed()

    asyncio.run(_run())


def test_dapr_collector_emits_schema_valid_trace_and_skips_state_probe_when_sidecar_down() -> None:
    """Regression for OMEGA7-Dapr F04 & F03: trace action must match ACTIONS_V2 and dead sidecar skips state probe."""
    import asyncio

    from backend.live_collector import collect_dapr_observations

    async def _run() -> None:
        async def _gw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            raw = await reader.read(2048)
            line = raw.decode("utf-8", errors="ignore").splitlines()[0] if raw else ""
            path = line.split(" ")[1] if len(line.split(" ")) > 1 else "/"
            if path == "/v1.0/healthz":
                writer.write(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
            else:
                writer.write(b"HTTP/1.1 500 Internal Server Error\r\nConnection: close\r\n\r\nerr")
            await writer.drain()
            writer.close()

        srv = await asyncio.start_server(_gw_handler, "127.0.0.1", 0)
        gw_port = srv.sockets[0].getsockname()[1]
        # Bind and close a socket to guarantee a refused port for the dead inventory sidecar
        dead_srv = await asyncio.start_server(_gw_handler, "127.0.0.1", 0)
        dead_port = dead_srv.sockets[0].getsockname()[1]
        dead_srv.close()
        await dead_srv.wait_closed()
        try:
            now = datetime(2026, 12, 22, 11, 15, 0, tzinfo=UTC)
            st = CollectorState()
            evs, snap = await collect_dapr_observations(
                {
                    "dapr-order-gateway": f"http://127.0.0.1:{gw_port}",
                    "dapr-inventory-service": f"http://127.0.0.1:{dead_port}",
                },
                invoke_probe=(
                    "dapr-order-gateway",
                    "dapr-inventory-service",
                    f"http://127.0.0.1:{gw_port}/v1.0/invoke/inventory-service/method/stock",
                ),
                state_probe=(f"http://127.0.0.1:{dead_port}", "pgstatestore", "probe", "dapr-statestore-pg"),
                tenant="t-dapr",
                source="dapr-api",
                trace_source="dapr-trace",
                state=st,
                now=now,
            )
            traces = [e for e in evs if e.kind == "trace"]
            assert len(traces) == 1
            assert traces[0].action == "request"
            assert traces[0].outcome == "failure"
            assert snap["state_probe"] == {"skipped": "sidecar_unhealthy"}
            assert "dapr-statestore-pg" not in {e.asset for e in evs}
        finally:
            srv.close()
            await srv.wait_closed()

    asyncio.run(_run())



