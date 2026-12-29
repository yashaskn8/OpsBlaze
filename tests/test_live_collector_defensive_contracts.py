"""Owned, mocked or disposable loopback telemetry collector contracts.

No external targets, no live credentials, no write/invocation side effects.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)

import backend.live_collector as c

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
BASE = "http://127.0.0.1:18080"


def mock_http(monkeypatch, responses):
    """Exercise the actual async client request/response path without network."""
    actual = httpx.AsyncClient
    requests = []

    def handler(req):
        assert req.method == "GET"
        assert req.url.host == "127.0.0.1"
        requests.append(req)
        value = responses.get(req.url.path)
        if isinstance(value, Exception):
            raise value
        if callable(value):
            return value(req)
        if value is None:
            return httpx.Response(404, json={"missing": True})
        code, body = value
        return httpx.Response(code, json=body)

    def factory(**kwargs):
        kwargs.pop("transport", None)
        return actual(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(c.httpx, "AsyncClient", factory)
    return requests


@pytest.mark.asyncio
async def test_prometheus_healthy_target_and_query_contract(monkeypatch):
    calls = mock_http(
        monkeypatch,
        {
            "/-/healthy": (200, {}),
            "/api/v1/targets": (
                200,
                {
                    "data": {
                        "activeTargets": [
                            {"labels": {"job": "prometheus"}, "health": "up"},
                            {"labels": {"job": "app_worker"}, "health": "up"},
                            {
                                "labels": {"job": "db"},
                                "health": "down",
                                "lastError": "private credential text not an event field",
                            },
                        ]
                    }
                },
            ),
            "/api/v1/query": (200, {"data": {"result": [{"value": [1, "42"]}]}}),
        },
    )
    state = c.CollectorState(consecutive_failures={"prom": 2})
    events, snap = await c.collect_prometheus_server_observations(
        BASE, tenant="t", source="prom", state=state, now=NOW
    )
    assert snap["reachable"] and snap["targets_up"] == 1 and snap["targets_down"] == 1
    assert snap["down_jobs"] == ["db"] and snap["tsdb_head_series"] == 42
    assert {e.asset: e.outcome for e in events} == {
        "prometheus-server": "success",
        "app-worker": "success",
        "db": "failure",
    }
    assert all("credential" not in e.model_dump_json() for e in events)
    assert (
        state.consecutive_failures["prom"] == 0
        and state.last_success_by_source["prom"] == NOW.isoformat()
    )
    assert calls[-1].url.params["query"] == "prometheus_tsdb_head_series"


@pytest.mark.asyncio
@pytest.mark.parametrize("health", [503, httpx.ReadTimeout("fixture timeout")])
async def test_prometheus_health_failure_never_queries_targets(monkeypatch, health):
    entry = health if isinstance(health, Exception) else (health, {})
    calls = mock_http(monkeypatch, {"/-/healthy": entry})
    state = c.CollectorState()
    events, snap = await c.collect_prometheus_server_observations(
        BASE, tenant="t", source="prom", state=state, now=NOW
    )
    assert not snap["reachable"] and len(events) == 1 and events[0].outcome == "failure"
    assert (
        state.consecutive_failures["prom"] == 1
        and "prom" not in state.last_success_by_source
    )
    assert [r.url.path for r in calls] == ["/-/healthy"]


@pytest.mark.asyncio
async def test_prometheus_optional_nan_query_and_invalid_target_do_not_invent_metrics(
    monkeypatch,
):
    mock_http(
        monkeypatch,
        {
            "/-/healthy": (200, {}),
            "/api/v1/targets": (
                200,
                {
                    "data": {
                        "activeTargets": [
                            {"labels": {"job": "invalid asset %"}, "health": "down"},
                            {"labels": {"job": "uncertain"}, "health": "unknown"},
                            {"labels": {"job": "real-db"}, "health": "down"},
                        ]
                    }
                },
            ),
            "/api/v1/query": (200, {"data": {"result": [{"value": [1, "NaN"]}]}}),
        },
    )
    events, snap = await c.collect_prometheus_server_observations(
        BASE, tenant="t", source="prom", state=c.CollectorState(), now=NOW
    )
    assert snap["tsdb_head_series"] is None
    assert any(e.asset == "real-db" and e.outcome == "failure" for e in events)
    assert not any(e.asset == "uncertain" and e.outcome == "failure" for e in events)


class FakePg:
    def __init__(self, row=None, exc=None):
        self.row = (
            row
            if row is not None
            else {
                "total_conns": 3,
                "active_conns": 2,
                "lock_waits": 0,
                "rollbacks": 1,
                "db_bytes": 4096,
            }
        )
        self.exc = exc
        self.fetches = []
        self.closed = []

    async def fetchrow(self, query, **kwargs):
        self.fetches.append((query, kwargs))
        if self.exc:
            raise self.exc
        assert "SELECT" in query and "pg_stat_activity" in query
        return self.row

    async def close(self, timeout):
        self.closed.append(timeout)


@pytest.mark.asyncio
@pytest.mark.parametrize("locked", [False, True])
async def test_pg_read_only_health_lock_wait_and_close(monkeypatch, locked):
    conn = FakePg()
    conn.row["lock_waits"] = int(locked)
    connect = AsyncMock(return_value=conn)
    monkeypatch.setattr(c.asyncpg, "connect", connect)
    state = c.CollectorState(consecutive_failures={"db": 1})
    events, snap = await c.collect_postgres_observations(
        "fixture-dsn", tenant="t", source="db", state=state, now=NOW
    )
    assert snap["reachable"] and snap["lock_waits"] == int(locked)
    assert len(events) == 1 and events[0].queue_depth == int(locked)
    assert events[0].action == ("degradation" if locked else "recovery")
    assert conn.fetches[0][1].get("timeout", 0) > 0
    assert conn.closed == [2] and state.consecutive_failures["db"] == 0
    connect.assert_awaited_once_with("fixture-dsn", timeout=3)


@pytest.mark.asyncio
async def test_pg_connect_failure_and_query_failure_have_receipt_without_success(
    monkeypatch,
):
    state = c.CollectorState()
    connect = AsyncMock(side_effect=OSError("do not emit raw dsn"))
    monkeypatch.setattr(c.asyncpg, "connect", connect)
    ev, snap = await c.collect_postgres_observations(
        "fixture-dsn", tenant="t", source="db", state=state, now=NOW
    )
    assert not snap["reachable"] and snap["error"] == "OSError" and len(ev) == 1
    conn = FakePg(exc=TimeoutError())
    monkeypatch.setattr(c.asyncpg, "connect", AsyncMock(return_value=conn))
    ev2, snap2 = await c.collect_postgres_observations(
        "fixture-dsn", tenant="t", source="db", state=state, now=NOW
    )
    assert not snap2["reachable"] and len(ev2) == 1 and ev2[0].outcome == "failure"
    assert (
        state.consecutive_failures["db"] == 2
        and "db" not in state.last_success_by_source
    )
    assert conn.closed == [2]


@pytest.mark.asyncio
async def test_pg_cancellation_propagates_and_closes_without_false_health(monkeypatch):
    conn = FakePg(exc=asyncio.CancelledError())
    monkeypatch.setattr(c.asyncpg, "connect", AsyncMock(return_value=conn))
    state = c.CollectorState()
    with pytest.raises(asyncio.CancelledError):
        await c.collect_postgres_observations(
            "fixture-dsn", tenant="t", source="db", state=state, now=NOW
        )
    assert conn.closed == [2] and "db" not in state.last_success_by_source


@pytest.mark.asyncio
async def test_airflow_invalid_health_shape_does_not_mark_success(monkeypatch):
    calls = mock_http(monkeypatch, {"/health": (200, ["not a health object"])})
    state = c.CollectorState()
    events, snap = await c.collect_airflow_api_observations(
        BASE, tenant="t", source="af", state=state, max_retries=0, now=NOW
    )
    assert (
        not snap["reachable"] and len(events) == 1 and events[0].asset == "airflow-api"
    )
    assert events[0].outcome == "failure" and state.consecutive_failures["af"] == 1
    assert "af" not in state.last_success_by_source and len(calls) == 1


@pytest.mark.asyncio
async def test_airflow_per_run_duration_retry_and_paths(monkeypatch):
    calls = mock_http(
        monkeypatch,
        {
            "/health": (
                200,
                {
                    "metadatabase": {"status": "healthy"},
                    "scheduler": {"status": "healthy"},
                    "dag_processor": {"status": "healthy"},
                },
            ),
            "/api/v1/pools": (
                200,
                {"pools": [{"name": "default", "queued_slots": 4, "running_slots": 2, "open_slots": 1}], "total_entries": 1},
            ),
            "/api/v1/dags/~/dagRuns": (
                200,
                {
                    "dag_runs": [
                        {
                            "dag_id": "etl",
                            "dag_run_id": "r1",
                            "state": "success",
                            "start_date": "2026-12-28T10:00:00Z",
                            "end_date": "2026-12-28T10:00:02Z",
                        },
                        {
                            "dag_id": "etl",
                            "dag_run_id": "r2",
                            "state": "failed",
                            "start_date": "invalid",
                            "end_date": "2026-12-28T10:00:02Z",
                        },
                    ]
                },
            ),
            "/api/v1/dags/etl/dagRuns/r1/taskInstances": (
                200,
                {
                    "task_instances": [
                        {"task_id": "a", "try_number": 2, "state": "success"}
                    ]
                },
            ),
        },
    )
    state = c.CollectorState()
    events, snap = await c.collect_airflow_api_observations(
        BASE, tenant="t", source="af", state=state, max_retries=0, now=NOW
    )
    assert (
        snap["queued_tasks"] == 4
        and snap["failed_runs"] == 1
        and snap["retried_tasks"] == 1
    )
    assert snap["task_durations_s"] == [2.0]
    assert [
        e.latency_ms
        for e in events
        if e.asset == "airflow-worker" and e.outcome == "failure"
    ] == [None]
    assert any(e.asset == "airflow-worker" and e.latency_ms == 2000.0 for e in events)
    assert all(r.method == "GET" for r in calls)


def test_log_cap_defers_unprocessed_lines_and_partial_line_survives_restart(tmp_path):
    p = tmp_path / "app.log"
    state = c.CollectorState()
    p.write_bytes(b"ERROR one\nERROR two\nERROR three\nERROR incom")
    seen = []
    for i in range(3):
        ev, _ = c.collect_log_file_observations(
            {"app": p},
            tenant="t",
            source="logs",
            state=state,
            max_lines_per_file=1,
            now=NOW,
        )
        assert len(ev) == 1
        seen.extend(e.event_id for e in ev)
    assert len(set(seen)) == 3
    statefile = tmp_path / "state.json"
    state.save(statefile)
    state = c.CollectorState.load(statefile)
    ev, _ = c.collect_log_file_observations(
        {"app": p},
        tenant="t",
        source="logs",
        state=state,
        max_lines_per_file=1,
        now=NOW,
    )
    assert not ev
    with p.open("ab") as f:
        f.write(b"plete\n")
    ev, _ = c.collect_log_file_observations(
        {"app": p},
        tenant="t",
        source="logs",
        state=state,
        max_lines_per_file=1,
        now=NOW,
    )
    assert len(ev) == 1 and ev[0].event_id not in seen


def test_host_tcp_zeros_are_not_fabricated_as_connection_or_measured_bytes(monkeypatch):
    monkeypatch.setattr(
        c,
        "_read_proc_metrics",
        lambda p: {
            "cpu_ratio": 0.2,
            "memory_ratio": 0.2,
            "rss_bytes": 1000.0,
            "procs": 1.0,
        },
    )
    monkeypatch.setattr(
        c, "_read_local_tcp_connections", lambda p: {"established": 0, "listen": 0}
    )
    _, net, _ = c.collect_host_and_network_observations(
        tenant="t",
        metric_source="host",
        net_source="net",
        state=c.CollectorState(),
        now=NOW,
    )
    assert (
        net[0].connections == 0
        and net[0].bytes_sent is None
        and net[0].outcome == "unknown"
    )


@pytest.mark.asyncio
async def test_otlp_wrong_path_empty_malformed_and_valid_batches(monkeypatch):
    rx = c.LocalOTLPMetricsReceiver()
    port = await rx.start()
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            url = f"http://127.0.0.1:{port}"
            a = await client.get(url + "/v1/metrics")
            b = await client.post(url + "/wrong", json={})
            d = await client.post(
                url + "/v1/metrics",
                content=b"{bad",
                headers={"content-type": "application/json"},
            )
            e = await client.post(url + "/v1/metrics", content=b"")
            assert all(r.status_code >= 400 for r in (a, b, d, e))
            assert rx.received_batches == 0 and rx.last_received_at is None
            ok = await client.post(
                url + "/v1/metrics",
                json={
                    "resourceMetrics": [
                        {"scopeMetrics": [{"metrics": [{"name": "fixture.metric"}]}]}
                    ]
                },
            )
            assert (
                ok.status_code == 200
                and rx.received_batches == 1
                and rx.metric_names == {"fixture.metric"}
            )
    finally:
        await rx.stop()


def test_freshness_future_or_invalid_clock_never_claims_freshness():
    state = c.CollectorState(
        last_success_by_source={
            "future": (NOW + timedelta(seconds=60)).isoformat(),
            "bad": "not-time",
            "naive": "2026-12-28T11:59:59",
        }
    )
    report = c.collector_freshness_report(state, ["future", "bad", "naive"], now=NOW)
    assert not report["all_fresh"] and report["missing_or_stale_sources"] == [
        "future",
        "bad",
        "naive",
    ]


@pytest.mark.asyncio
async def test_gitea_authorization_wall_and_webhook_are_not_recovery(monkeypatch):
    mock_http(
        monkeypatch,
        {
            "/api/healthz": (401, {"message": "unauthorized"}),
            "/api/v1/version": (403, {}),
            "/wh": (401, {}),
        },
    )
    state = c.CollectorState()
    events, snap = await c.collect_gitea_observations(
        BASE, tenant="t", source="gt", state=state, webhook_url=BASE + "/wh", now=NOW
    )
    assert not snap["webhook_healthy"] and state.consecutive_failures["gt"] == 1
    assert "gt" not in state.last_success_by_source
    assert not any(
        e.asset == "gitea-postgres" or e.outcome == "success" for e in events
    )


@pytest.mark.asyncio
async def test_grafana_unauthorized_or_org_authorization_not_database_evidence(
    monkeypatch,
):
    for responses in (
        {"/api/health": (401, {})},
        {"/api/health": (200, {"database": "ok"}), "/api/org": (403, {})},
    ):
        calls = mock_http(monkeypatch, responses)
        state = c.CollectorState()
        events, snap = await c.collect_grafana_observations(
            BASE,
            tenant="t",
            source="gf",
            state=state,
            auth=("fixture", "secret"),
            datasource_uids={"ds": "uid"},
            now=NOW,
        )
        assert snap["error"] in {"HTTPStatusError", "PermissionError"}
        assert not any(
            e.asset == "grafana-postgres" and e.outcome == "failure" for e in events
        )
        assert not any("/datasources/" in r.url.path for r in calls)
        assert (
            "gf" not in state.last_success_by_source
            and state.consecutive_failures["gf"] == 1
        )
        monkeypatch.undo()


@pytest.mark.asyncio
async def test_grafana_datasource_health_and_optional_timeout(monkeypatch):
    calls = mock_http(
        monkeypatch,
        {
            "/api/health": (200, {"database": "ok", "version": "fixture"}),
            "/api/org": (200, {}),
            "/api/datasources/uid/good/health": (200, {"status": "OK"}),
            "/api/datasources/uid/bad/health": (503, {"status": "ERROR"}),
            "/api/datasources/uid/timeout/health": httpx.ReadTimeout("fixture"),
        },
    )
    state = c.CollectorState()
    events, snap = await c.collect_grafana_observations(
        BASE,
        tenant="t",
        source="gf",
        state=state,
        auth=("fixture", "secret"),
        datasource_uids={"good-ds": "good", "bad-ds": "bad", "timeout-ds": "timeout"},
        now=NOW,
    )
    assert snap["database_status"] == "ok" and snap["datasources"]["good-ds"]["ok"]
    assert (
        not snap["datasources"]["bad-ds"]["ok"]
        and snap["datasources"]["timeout-ds"]["error"] == "ReadTimeout"
    )
    assert {e.asset: e.outcome for e in events} == {
        "grafana-server": "success",
        "good-ds": "success",
        "bad-ds": "failure",
        "timeout-ds": "failure",
    }
    assert all(r.headers.get("authorization") is not None for r in calls)


@pytest.mark.asyncio
async def test_keycloak_oidc_jwks_and_failed_ready(monkeypatch):
    mock_http(
        monkeypatch,
        {
            "/health/ready": (
                200,
                {"status": "UP", "checks": [{"name": "database", "status": "UP"}]},
            ),
            "/realms/test/.well-known/openid-configuration": (
                200,
                {"issuer": "fixture"},
            ),
            "/realms/test/protocol/openid-connect/certs": (200, {"keys": [{"kty": "RSA", "kid": "fixture-a"}, {"kty": "EC", "kid": "fixture-b"}]}),
        },
    )
    state = c.CollectorState()
    ev, s = await c.collect_keycloak_observations(
        BASE, BASE, realm="test", tenant="t", source="kc", state=state, now=NOW
    )
    assert s["ready"] and s["jwks_keys"] == 2 and ev[0].outcome == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_opensearch_saturation_does_not_depend_on_node_order(monkeypatch, reverse):
    peers = {
        "private-node-a": {"jvm": {"mem": {"heap_used_percent": 99}},
                           "fs": {"total": {"total_in_bytes": 100, "available_in_bytes": 75}}},
        "private-node-b": {"jvm": {"mem": {"heap_used_percent": 10}},
                           "fs": {"total": {"total_in_bytes": 100, "available_in_bytes": 6}}},
    }
    calls = mock_http(monkeypatch, {
        "/_cluster/health": (200, {"status": "green", "number_of_nodes": 2}),
        "/_nodes/stats/jvm,fs,indices": (200, {"nodes": dict(reversed(peers.items())) if reverse else peers}),
    })
    events, snap = await c.collect_opensearch_observations(
        BASE, tenant="t", source="os", state=c.CollectorState(), now=NOW
    )
    assert len(calls) == 2
    assert [e.action for e in events] == ["saturation", "saturation"]
    assert [e.memory_ratio for e in events] == [0.99, 0.94]
    assert all(e.tenant == "t" and e.source == "os" for e in events)
    assert snap["heap_complete"] and snap["fs_complete"]
    assert snap["doc_count"] is None
    assert "private-node" not in repr((snap, events))


@pytest.mark.asyncio
@pytest.mark.parametrize("heap,disk_free,actions", [
    (22, 90, []), (98, 90, ["opensearch-node"]), (22, 1, ["opensearch-storage"]),
])
async def test_partial_opensearch_stats_cannot_clear_unobserved_nodes(monkeypatch, heap, disk_free, actions):
    mock_http(monkeypatch, {
        "/_cluster/health": (200, {"status": "green", "number_of_nodes": 2}),
        "/_nodes/stats/jvm,fs,indices": (200, {
            "_nodes": {"total": 2, "successful": 1, "failed": 1},
            "nodes": {"a": {"jvm": {"mem": {"heap_used_percent": heap}},
                            "fs": {"total": {"total_in_bytes": 100, "available_in_bytes": disk_free}}}},
        }),
    })
    events, snap = await c.collect_opensearch_observations(
        BASE, tenant="t", source="os", state=c.CollectorState(), now=NOW
    )
    assert [e.asset for e in events] == actions
    assert all(e.action == "saturation" for e in events)
    assert snap["reachable"] and not snap["heap_complete"] and not snap["fs_complete"]


@pytest.mark.asyncio
async def test_opensearch_storage_decision_precedes_display_rounding(monkeypatch):
    mock_http(monkeypatch, {
        "/_cluster/health": (200, {"status": "green", "number_of_nodes": 1}),
        "/_nodes/stats/jvm,fs,indices": (200, {"nodes": {"a": {
            "jvm": {"mem": {"heap_used_percent": 19}},
            "fs": {"total": {"total_in_bytes": 100000, "available_in_bytes": 8001}},
        }}}),
    })
    events, snap = await c.collect_opensearch_observations(
        BASE, tenant="t", source="os", state=c.CollectorState(), now=NOW
    )
    assert snap["fs_used_ratio"] == 0.92 and snap["fs_saturated"] is False
    assert [e.action for e in events] == ["recovery", "recovery"]


@pytest.mark.asyncio
async def test_opensearch_stats_unavailable_does_not_invent_storage_recovery(
    monkeypatch,
):
    mock_http(
        monkeypatch,
        {
            "/_cluster/health": (200, {"status": "green", "unassigned_shards": 0}),
            "/_nodes/stats/jvm,fs,indices": (403, {}),
        },
    )
    state = c.CollectorState()
    events, snap = await c.collect_opensearch_observations(
        BASE, tenant="t", source="os", state=state, now=NOW
    )
    assert snap["reachable"] and snap["fs_used_ratio"] is None
    assert not any(e.asset == "opensearch-storage" for e in events)
    assert events[0].memory_ratio is None


@pytest.mark.asyncio
async def test_opensearch_real_stats_saturation_and_401_not_health(monkeypatch):
    mock_http(
        monkeypatch,
        {
            "/_cluster/health": (200, {"status": "green", "unassigned_shards": 0}),
            "/_nodes/stats/jvm,fs,indices": (
                200,
                {
                    "nodes": {
                        "n": {
                            "jvm": {"mem": {"heap_used_percent": 95}},
                            "fs": {
                                "total": {
                                    "total_in_bytes": 100,
                                    "available_in_bytes": 4,
                                }
                            },
                            "indices": {"docs": {"count": 11}},
                        }
                    }
                },
            ),
        },
    )
    ev, s = await c.collect_opensearch_observations(
        BASE, tenant="t", source="os", state=c.CollectorState(), now=NOW
    )
    assert s["fs_used_ratio"] == 0.96 and s["doc_count"] == 11
    assert {e.asset: e.action for e in ev} == {
        "opensearch-node": "saturation",
        "opensearch-storage": "saturation",
    }
    monkeypatch.undo()
    mock_http(monkeypatch, {"/_cluster/health": (401, {})})
    state = c.CollectorState()
    ev, s = await c.collect_opensearch_observations(
        BASE, tenant="t", source="os", state=state, now=NOW
    )
    assert not s["reachable"] and "os" not in state.last_success_by_source
    assert state.consecutive_failures["os"] == 1 and not any(
        e.outcome == "success" for e in ev
    )


@pytest.mark.asyncio
async def test_dapr_mixed_sidecar_invoke_timeout_and_unknown_store_sidecar_not_probed(
    monkeypatch,
):
    calls = mock_http(
        monkeypatch,
        {"/v1.0/healthz": (204, {}), "/invoke": httpx.ReadTimeout("fixture")},
    )
    state = c.CollectorState()
    ev, s = await c.collect_dapr_observations(
        {"gw": BASE},
        invoke_probe=("caller", "callee", BASE + "/invoke"),
        state_probe=("http://127.0.0.1:18081", "store", "key", "state"),
        tenant="t",
        source="dapr",
        trace_source="trace",
        state=state,
        now=NOW,
    )
    assert s["state_probe"]["skipped"] == "sidecar_health_unknown"
    assert not any("/state/" in r.url.path for r in calls)
    assert any(
        e.action == "dependency_timeout" and e.source == "trace" and e.peer == "callee"
        for e in ev
    )


@pytest.mark.asyncio
async def test_prometheus_optional_telemetry_failures_preserve_only_health(monkeypatch):
    for target_result, query_result in (
        (403, 503),
        (httpx.ReadTimeout("target"), httpx.ReadTimeout("query")),
    ):

        def response(value):
            return value if isinstance(value, Exception) else (value, {})

        requests = mock_http(
            monkeypatch,
            {
                "/-/healthy": (200, {}),
                "/api/v1/targets": response(target_result),
                "/api/v1/query": response(query_result),
            },
        )
        events, snap = await c.collect_prometheus_server_observations(
            BASE, tenant="t", source="prom", state=c.CollectorState(), now=NOW
        )
        assert snap["reachable"] and snap["tsdb_head_series"] is None
        assert len(events) == 1 and events[0].asset == "prometheus-server"
        assert events[0].outcome == "success"
        assert {r.url.path for r in requests} == {
            "/-/healthy",
            "/api/v1/targets",
            "/api/v1/query",
        }
        monkeypatch.undo()


@pytest.mark.asyncio
async def test_pg_malformed_query_row_and_close_fault_not_healthy(monkeypatch):
    conn = FakePg(
        row={
            "total_conns": -1,
            "active_conns": 2,
            "lock_waits": 0,
            "rollbacks": 0,
            "db_bytes": 10,
        }
    )
    conn.close = AsyncMock(side_effect=OSError("close fixture"))
    monkeypatch.setattr(c.asyncpg, "connect", AsyncMock(return_value=conn))
    state = c.CollectorState()
    ev, snap = await c.collect_postgres_observations(
        "fixture-dsn", tenant="t", source="db", state=state, now=NOW
    )
    assert not snap["reachable"] and snap["collector_status"] == "INVALID_TELEMETRY"
    assert not ev and state.consecutive_failures["db"] == 1
    assert "db" not in state.last_success_by_source
    conn.close.assert_awaited_once_with(timeout=2)


@pytest.mark.asyncio
async def test_airflow_retry_recovers_real_health_and_optional_probes_fail_without_claims(
    monkeypatch,
):
    health_calls = 0

    def health(_req):
        nonlocal health_calls
        health_calls += 1
        if health_calls == 1:
            return httpx.Response(503, json={})
        return httpx.Response(
            200,
            json={
                "metadatabase": {"status": "unhealthy"},
                "scheduler": {"status": "unhealthy"},
            },
        )

    requests = mock_http(
        monkeypatch,
        {
            "/health": health,
            "/api/v1/pools": httpx.ReadTimeout("pools"),
            "/api/v1/dags/~/dagRuns": httpx.ReadTimeout("runs"),
        },
    )
    state = c.CollectorState(consecutive_failures={"af": 2})
    ev, snap = await c.collect_airflow_api_observations(
        BASE, tenant="t", source="af", state=state, max_retries=1, now=NOW
    )
    assert health_calls == 2 and len(requests) == 4
    assert snap["reachable"] and snap["scheduler_status"] == "unhealthy"
    assert snap["metadatabase_status"] == "unhealthy"
    assert {e.asset: e.outcome for e in ev} == {
        "airflow-api": "failure",
        "airflow-scheduler": "failure",
        "airflow-postgres": "failure",
    }
    assert (
        state.consecutive_failures["af"] == 0
    )  # valid observed failures still prove telemetry availability


def test_oversized_log_line_never_emits_fragment_and_keeps_next_entry(tmp_path):
    p = tmp_path / "oversize.log"
    limit = 1024 * 1024
    p.write_bytes(
        b"INFO " + b"x" * (2 * limit) + b" ERROR fragment\nERROR full record\n"
    )
    state = c.CollectorState()
    first, counts = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert not first and counts["oversized_lines_dropped"] == 1
    saved = tmp_path / "state.json"
    state.save(saved)
    state = c.CollectorState.load(saved)
    second, counts = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert not second and counts["lines_scanned"] == 0
    third, counts = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert len(third) == counts["errors"] == counts["lines_scanned"] == 1
    assert not state.log_discarding
    assert state.log_offsets[str(p.resolve())] == p.stat().st_size


def test_freshness_distinguishes_missing_aging_failed_and_health():
    state = c.CollectorState(
        last_success_by_source={
            "stale": (NOW - timedelta(seconds=120.1)).isoformat(),
            "edge": (NOW - timedelta(seconds=120)).isoformat(),
            "failed": NOW.isoformat(),
        },
        consecutive_failures={"failed": 2},
    )
    report = c.collector_freshness_report(
        state, ["missing", "stale", "edge", "failed"], now=NOW
    )
    assert report["missing_or_stale_sources"] == ["missing", "stale", "failed"]
    assert report["sources"]["edge"]["status"] == "FRESH"
    assert report["sources"]["missing"]["age_seconds"] is None
    assert report["sources"]["stale"]["age_seconds"] == 120.1
    assert report["sources"]["failed"]["consecutive_failures"] == 2


@pytest.mark.asyncio
async def test_otlp_bounded_http_envelope_and_valid_empty_no_freshness():
    rx = c.LocalOTLPMetricsReceiver()
    port = await rx.start()

    async def raw(headers):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(
                b"POST /v1/metrics HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                + headers
                + b"\r\n\r\n"
            )
            await writer.drain()
            return await asyncio.wait_for(reader.read(), timeout=3)
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        assert b"413 Payload Too Large" in await raw(b"Content-Length: 2097153")
        assert b"400 Bad Request" in await raw(
            b"Content-Length: 1\r\nContent-Length: 1"
        )
        assert b"400 Bad Request" in await raw(b"Content-Length: invalid")
        assert b"400 Bad Request" in await raw(b"Transfer-Encoding: chunked")
        assert b"415 Unsupported Media Type" in await raw(
            b"Content-Length: 1\r\nContent-Type: text/plain"
        )
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            url = f"http://127.0.0.1:{port}/v1/metrics"
            for bad in (
                {"resourceMetrics": {}},
                {"resourceMetrics": [{"scopeMetrics": {}}]},
                {"resourceMetrics": [{"scopeMetrics": [{"metrics": [None]}]}]},
            ):
                assert (await client.post(url, json=bad)).status_code == 400
            assert (
                await client.post(url, json={"resourceMetrics": []})
            ).status_code == 200
            assert (
                rx.received_batches == 0
                and rx.last_received_at is None
                and not rx.metric_names
            )
            headers = {"Content-Type": "application/x-protobuf"}
            # Unknown-only or zero-length protobuf envelopes are valid empty
            # exports, not evidence that any actual metric was delivered.
            for empty in (b"\x08\x96\x01", b""):
                assert (
                    await client.post(url, content=empty, headers=headers)
                ).status_code == 200
            assert (
                await client.post(url, content=b"arbitrary junk", headers=headers)
            ).status_code == 400
            assert (
                await client.post(url, content=b"arbitrary junk")
            ).status_code == 400
            assert (await client.post(url, json={})).status_code == 200
            assert (
                rx.received_batches == 0
                and rx.last_received_at is None
                and not rx.metric_names
            )
            message = ExportMetricsServiceRequest()
            scope = message.resource_metrics.add().scope_metrics.add()
            scope.metrics.add().name = "fixture.binary.metric"
            body = message.SerializeToString()
            assert (
                await client.post(url, content=body, headers=headers)
            ).status_code == 200
            assert rx.received_batches == 1 and rx.metric_names == {
                "fixture.binary.metric"
            }
            nameless = scope.metrics.add()
            nameless.gauge.data_points.add().as_double = 1.0
            assert (
                await client.post(
                    url, content=message.SerializeToString(), headers=headers
                )
            ).status_code == 400
            assert rx.received_batches == 1 and rx.metric_names == {
                "fixture.binary.metric"
            }
    finally:
        await rx.stop()
        await rx.stop()


@pytest.mark.asyncio
async def test_gitea_valid_health_optional_version_and_webhook_transport_failures(
    monkeypatch,
):
    mock_http(
        monkeypatch,
        {
            "/api/healthz": (
                200,
                {"status": "pass", "checks": {"database:ping": [{"status": "pass"}]}},
            ),
            "/api/v1/version": httpx.ReadTimeout("version"),
            "/wh": httpx.ConnectError("webhook"),
        },
    )
    state = c.CollectorState(consecutive_failures={"gt": 2})
    events, snap = await c.collect_gitea_observations(
        BASE, tenant="t", source="gt", state=state, webhook_url=BASE + "/wh", now=NOW
    )
    assert (
        snap["db_healthy"] is True
        and snap["version"] is None
        and not snap["webhook_healthy"]
    )
    assert {e.asset: e.outcome for e in events} == {
        "gitea-server": "success",
        "gitea-webhook-relay": "failure",
    }
    assert state.consecutive_failures["gt"] == 0


@pytest.mark.asyncio
async def test_grafana_db_backed_probe_failure_skips_datasources(monkeypatch):
    requests = mock_http(
        monkeypatch, {"/api/health": (200, {"database": "ok"}), "/api/org": (503, {"database": "failing"})}
    )
    state = c.CollectorState()
    ev, snap = await c.collect_grafana_observations(
        BASE,
        tenant="t",
        source="gf",
        state=state,
        auth=("fixture", "secret"),
        datasource_uids={"ds": "uid"},
        now=NOW,
    )
    assert (
        snap["database_status"] == "failing"
        and snap["datasources_skipped_reason"] == "server_or_database_unhealthy"
    )
    assert {e.asset: e.outcome for e in ev} == {
        "grafana-postgres": "failure",
        "grafana-server": "failure",
    }
    assert len(requests) == 2 and state.last_success_by_source["gf"] == NOW.isoformat()


@pytest.mark.asyncio
async def test_keycloak_reported_database_failure_and_management_transport_failure(
    monkeypatch,
):
    mock_http(
        monkeypatch,
        {
            "/health/ready": (
                503,
                {"status": "DOWN", "checks": [{"name": "database", "status": "DOWN"}]},
            ),
            "/realms/test/.well-known/openid-configuration": (503, {}),
        },
    )
    state = c.CollectorState()
    ev, snap = await c.collect_keycloak_observations(
        BASE, BASE, realm="test", tenant="t", source="kc", state=state, now=NOW
    )
    assert not snap["ready"] and any(
        e.asset == "keycloak-postgres" and e.outcome == "failure" for e in ev
    )
    monkeypatch.undo()
    requests = mock_http(
        monkeypatch, {"/health/ready": httpx.ConnectError("management")}
    )
    state = c.CollectorState()
    ev, snap = await c.collect_keycloak_observations(
        BASE, BASE, realm="test", tenant="t", source="kc", state=state, now=NOW
    )
    assert len(requests) == 1 and not snap["reachable"]
    assert (
        len(ev) == 1 and ev[0].asset == "keycloak-server" and ev[0].outcome == "failure"
    )
    assert (
        state.consecutive_failures["kc"] == 1
        and "kc" not in state.last_success_by_source
    )


@pytest.mark.asyncio
async def test_opensearch_red_health_and_optional_stats_timeout(monkeypatch):
    mock_http(
        monkeypatch,
        {
            "/_cluster/health": (200, {"status": "red", "unassigned_shards": 12}),
            "/_nodes/stats/jvm,fs,indices": httpx.ReadTimeout("stats"),
        },
    )
    ev, snap = await c.collect_opensearch_observations(
        BASE, tenant="t", source="os", state=c.CollectorState(), now=NOW
    )
    assert snap["cluster_status"] == "red" and snap["unassigned_shards"] == 12
    assert len(ev) == 1 and ev[0].outcome == "failure" and ev[0].memory_ratio is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["ok", "http", "transport", "sidecar", "sidecar_transport"]
)
async def test_dapr_read_only_probe_outcomes_and_attribution(monkeypatch, outcome):
    sidecar = (
        (503, {})
        if outcome == "sidecar"
        else httpx.ConnectError("sidecar")
        if outcome == "sidecar_transport"
        else (204, {})
    )
    invoke = (
        httpx.ConnectError("invoke")
        if outcome == "transport"
        else (503, {})
        if outcome == "http"
        else (200, {})
    )
    store = (
        httpx.ReadTimeout("store")
        if outcome == "transport"
        else (503, {})
        if outcome == "http"
        else (204, {})
    )
    requests = mock_http(
        monkeypatch,
        {"/v1.0/healthz": sidecar, "/invoke": invoke, "/v1.0/state/store/key": store},
    )
    state = c.CollectorState()
    ev, snap = await c.collect_dapr_observations(
        {"gw": BASE},
        invoke_probe=("caller", "callee", BASE + "/invoke"),
        state_probe=(BASE, "store", "key", "state"),
        tenant="t",
        source="dapr",
        trace_source="trace",
        state=state,
        now=NOW,
    )
    trace = next(e for e in ev if e.kind == "trace")
    assert (
        trace.asset == "caller" and trace.peer == "callee" and trace.action == "request"
    )
    assert trace.outcome == (
        "failure" if outcome in ("http", "transport") else "success"
    )
    if outcome in ("sidecar", "sidecar_transport"):
        assert snap["state_probe"]["skipped"] == "sidecar_unhealthy"
        assert not any("/state/" in r.url.path for r in requests)
        assert (
            state.consecutive_failures["dapr"] == 1
            and "dapr" not in state.last_success_by_source
        )
        assert not any(e.asset == "state" for e in ev)
    else:
        assert (
            len(requests) == 3
            and state.last_success_by_source["dapr"] == NOW.isoformat()
        )
        assert snap["state_probe"]["ok"] == (outcome == "ok")
        assert next(e for e in ev if e.asset == "state").outcome == (
            "success" if outcome == "ok" else "failure"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body,content_type,expected",
    [
        (b"\x08\x96\x01", "application/x-protobuf", 200),
        (b"\x08\x96\x01", None, 200),
        (b"arbitrary junk", "application/x-protobuf", 400),
        (b"arbitrary junk", None, 400),
        (b"", "application/x-protobuf", 200),
    ],
)
async def test_otlp_nonmetric_binary_payload_never_proves_freshness(
    body, content_type, expected
):
    rx = c.LocalOTLPMetricsReceiver()
    port = await rx.start()
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            headers = {"Content-Type": content_type} if content_type else {}
            response = await client.post(
                f"http://127.0.0.1:{port}/v1/metrics", content=body, headers=headers
            )
            assert response.status_code == expected
            assert (
                rx.received_batches == 0
                and rx.last_received_at is None
                and not rx.metric_names
            )
    finally:
        await rx.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "meta,scheduler,known_asset",
    [
        ("unknown", "unknown", None),
        ("unknown", "healthy", "airflow-scheduler"),
        ("unhealthy", "unknown", "airflow-postgres"),
    ],
)
async def test_airflow_unknown_health_is_not_unhealthy_or_complete_freshness(
    monkeypatch, meta, scheduler, known_asset
):
    mock_http(
        monkeypatch,
        {
            "/health": (
                200,
                {"metadatabase": {"status": meta}, "scheduler": {"status": scheduler}},
            )
        },
    )
    state = c.CollectorState()
    ev, snap = await c.collect_airflow_api_observations(
        BASE, tenant="t", source="af", state=state, max_retries=0, now=NOW
    )
    assert snap["reachable"] and snap["collector_status"] == "INCOMPLETE_HEALTH"
    assert (
        "af" not in state.last_success_by_source
        and state.consecutive_failures["af"] == 1
    )
    if meta == "unknown":
        assert not any(e.asset in ("airflow-postgres", "airflow-api") for e in ev)
    if scheduler == "unknown":
        assert not any(e.asset == "airflow-scheduler" for e in ev)
    if known_asset:
        assert any(e.asset == known_asset for e in ev)
    else:
        assert not ev


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "http_status,payload,db_expected,app_expected",
    [
        (200, {"status": "pass"}, None, "success"),
        (
            503,
            {"status": "fail", "checks": {"database:ping": [{"status": "pass"}]}},
            True,
            "failure",
        ),
        (503, {"status": "fail", "checks": {"database:ping": [{}]}}, None, "failure"),
        (
            200,
            {"status": "fail", "checks": {"database:ping": [{"status": "fail"}]}},
            False,
            "failure",
        ),
    ],
)
async def test_gitea_database_only_attributed_to_explicit_ping_evidence(
    monkeypatch, http_status, payload, db_expected, app_expected
):
    mock_http(monkeypatch, {"/api/healthz": (http_status, payload)})
    state = c.CollectorState()
    ev, snap = await c.collect_gitea_observations(
        BASE, tenant="t", source="gt", state=state, now=NOW
    )
    assert snap["db_healthy"] is db_expected
    if db_expected is None:
        assert snap["collector_status"] == "INCOMPLETE_HEALTH"
        assert (
            "gt" not in state.last_success_by_source
            and state.consecutive_failures["gt"] == 1
        )
    else:
        assert state.last_success_by_source["gt"] == NOW.isoformat()
    assert next(e for e in ev if e.asset == "gitea-server").outcome == app_expected
    assert bool(
        [e for e in ev if e.asset == "gitea-postgres" and e.outcome == "failure"]
    ) == (db_expected is False)


def test_log_rotation_inode_replace_same_size_and_duplicate_text_reemits_new_record(
    tmp_path,
):
    p = tmp_path / "app.log"
    p.write_bytes(b"ERROR same record\n")
    state = c.CollectorState()
    first, _ = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert len(first) == 1
    statefile = tmp_path / "state.json"
    state.save(statefile)
    state = c.CollectorState.load(statefile)
    # The newly rotated file has same size, path and text but distinct inode.
    replacement = tmp_path / "replacement.log"
    replacement.write_bytes(b"ERROR same record\n")
    replacement.replace(p)
    second, _ = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert len(second) == 1 and second[0].event_id != first[0].event_id
    third, _ = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert not third


def test_legacy_log_state_migration_preserves_offset_and_greater_size_rotation(
    tmp_path,
):
    p = tmp_path / "app.log"
    previous = b"ERROR previous\n"
    p.write_bytes(previous)
    # An old persisted state has path offset but no inode/epoch information.
    state = c.CollectorState(log_offsets={str(p.resolve()): len(previous)})
    saved = tmp_path / "state.json"
    state.save(saved)
    state = c.CollectorState.load(saved)
    ev, _ = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert not ev and state.log_offsets[str(p.resolve())] == len(previous)
    assert state.log_identities[str(p.resolve())] == (p.stat().st_dev, p.stat().st_ino)
    with p.open("ab") as fh:
        fh.write(b"ERROR append\n")
    append, _ = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert len(append) == 1
    state.save(saved)
    state = c.CollectorState.load(saved)
    replacement = tmp_path / "new.log"
    replacement.write_bytes(b"ERROR first longer rotated record\nERROR second\n")
    replacement.replace(p)
    ev, _ = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert len(ev) == 2 and append[0].event_id not in {e.event_id for e in ev}
    # Copy-truncate shrink reuses inode, but must get a distinct generation.
    generation = state.log_generations[str(p.resolve())]
    p.write_bytes(b"ERROR tiny\n")
    ev, _ = c.collect_log_file_observations(
        {"app": p}, tenant="t", source="log", state=state, now=NOW
    )
    assert len(ev) == 1 and state.log_generations[str(p.resolve())] == generation + 1


def _controlled_proc_tree(monkeypatch, tmp_path):
    """Simulate Linux reads without changing the test runner's operating system."""
    def local_path(path):
        assert str(path).startswith("/proc/")
        return tmp_path / str(path).removeprefix("/proc/")

    monkeypatch.setattr(c, "Path", local_path)
    linux = SimpleNamespace(
        name="posix", cpu_count=lambda: 4, getloadavg=lambda: (1.0, 1.0, 1.0), sysconf=lambda _name: 4096,
    )
    monkeypatch.setattr(c, "os", linux)
    return local_path


@pytest.mark.parametrize("missing", ["getloadavg", "sysconf"])
def test_missing_posix_api_retains_independent_observations(monkeypatch, tmp_path, missing):
    path = _controlled_proc_tree(monkeypatch, tmp_path)
    monkeypatch.delattr(c.os, missing)
    path("/proc/666/statm").parent.mkdir(parents=True)
    path("/proc/666/statm").write_text("100 20\n")
    path("/proc/meminfo").write_text("MemTotal: 800 kB\n")
    path("/proc/net/tcp").parent.mkdir(parents=True)
    path("/proc/net/tcp").write_text("sl local_address rem_address st\n")
    state = c.CollectorState()
    metrics, network, snapshot = c.collect_host_and_network_observations(
        tenant="t", metric_source="host", net_source="net", state=state, pids=[666], now=NOW,
    )
    assert not metrics
    assert snapshot["proc"]["cpu_ratio"] == (None if missing == "getloadavg" else 0.25)
    assert snapshot["proc"]["memory_ratio"] == (None if missing == "sysconf" else 0.1)
    assert len(network) == 1 and network[0].connections == 0
    assert state.last_success_by_source == {"net": NOW.isoformat()}
    assert state.consecutive_failures == {"host": 1, "net": 0}


def test_missing_proc_and_tcp_reads_do_not_emit_zero_recovery_or_freshness(
    monkeypatch, tmp_path
):
    _controlled_proc_tree(monkeypatch, tmp_path)

    def unavailable():
        raise OSError("fixture denied loadavg")

    monkeypatch.setattr(c.os, "getloadavg", unavailable)
    state = c.CollectorState(consecutive_high_load=1)
    metrics, net, snap = c.collect_host_and_network_observations(
        tenant="t",
        metric_source="host",
        net_source="net",
        state=state,
        pids=[666],
        now=NOW,
    )
    assert not metrics and not net
    assert snap["proc"]["cpu_ratio"] is None and snap["proc"]["memory_ratio"] is None
    assert snap["tcp"]["established"] is None and snap["tcp"]["listen"] is None
    assert not state.last_success_by_source and state.consecutive_high_load == 0
    assert state.consecutive_failures == {"host": 1, "net": 1}


def test_malformed_memory_and_tcp_cannot_be_reported_as_measured_saturation_or_zero(
    monkeypatch, tmp_path
):
    path = _controlled_proc_tree(monkeypatch, tmp_path)
    path("/proc/666/statm").parent.mkdir(parents=True)
    path("/proc/666/statm").write_text("100 20\n")
    path("/proc/meminfo").write_text("MemTotal: not-a-number\n")
    path("/proc/net/tcp").parent.mkdir(parents=True)
    path("/proc/net/tcp").write_text("sl local_address rem_address st\n0: malformed\n")
    state = c.CollectorState()
    metrics, net, snap = c.collect_host_and_network_observations(
        tenant="t",
        metric_source="host",
        net_source="net",
        state=state,
        pids=[666],
        now=NOW,
    )
    assert not metrics and not net and not state.last_success_by_source
    assert snap["proc"]["cpu_ratio"] == 0.25 and snap["proc"]["rss_bytes"] == 81920.0
    assert snap["proc"]["memory_ratio"] is None and snap["tcp"]["listen"] is None


def test_real_proc_fixture_observed_zero_and_loopback_counts(monkeypatch, tmp_path):
    path = _controlled_proc_tree(monkeypatch, tmp_path)
    path("/proc/666/statm").parent.mkdir(parents=True)
    path("/proc/666/statm").write_text("100 20\n")
    path("/proc/meminfo").write_text("MemTotal: 800 kB\n")
    path("/proc/net/tcp").parent.mkdir(parents=True)
    # Network table contains actual matching loopback socket states and one foreign port.
    path("/proc/net/tcp").write_text(
        "sl local_address rem_address st\n0: 0100007F:1538 00000000:0000 0A\n1: 0100007F:1538 0100007F:AAAA 01\n2: 0100007F:ABCD 0100007F:ABCE 01\n3: 0100007F:1538 0101A8C0:ABCE 01\n"
    )
    state = c.CollectorState(consecutive_failures={"host": 2, "net": 2})
    metrics, net, snap = c.collect_host_and_network_observations(
        tenant="t",
        metric_source="host",
        net_source="net",
        state=state,
        pids=[666],
        ports={5432},
        now=NOW,
    )
    assert metrics[0].cpu_ratio == 0.25 and metrics[0].memory_ratio == 0.1
    assert snap["tcp"] == {"established": 1, "listen": 1} and net[0].connections == 2
    assert state.consecutive_failures == {"host": 0, "net": 0}
    assert {
        state.last_success_by_source["host"],
        state.last_success_by_source["net"],
    } == {NOW.isoformat()}
    _, net, snap = c.collect_host_and_network_observations(
        tenant="t",
        metric_source="host",
        net_source="net",
        state=state,
        pids=[666],
        ports=set(),
        now=NOW,
    )
    assert snap["tcp"] == {"established": 0, "listen": 0} and net[0].connections == 0
    assert net[0].bytes_sent is None and net[0].outcome == "unknown"


def test_explicit_empty_ports_never_fall_back_to_implicit_targets(monkeypatch):
    requested = []
    monkeypatch.setattr(
        c,
        "_read_proc_metrics",
        lambda _: {
            "cpu_ratio": 0.2,
            "memory_ratio": 0.1,
            "rss_bytes": 1.0,
            "procs": 1.0,
        },
    )

    def tcp(ports):
        requested.append(ports)
        return {"established": 0, "listen": 0}

    monkeypatch.setattr(c, "_read_local_tcp_connections", tcp)
    c.collect_host_and_network_observations(
        tenant="t",
        metric_source="host",
        net_source="net",
        state=c.CollectorState(),
        ports=set(),
        now=NOW,
    )
    assert requested == [set()]


def test_partial_host_observation_can_report_critical_memory_but_not_complete_freshness(
    monkeypatch,
):
    monkeypatch.setattr(
        c,
        "_read_proc_metrics",
        lambda _: {
            "cpu_ratio": None,
            "memory_ratio": 0.98,
            "rss_bytes": 1000.0,
            "procs": 1.0,
        },
    )
    monkeypatch.setattr(
        c,
        "_read_local_tcp_connections",
        lambda _: {"established": None, "listen": None},
    )
    state = c.CollectorState(consecutive_high_load=1)
    metric, net, _ = c.collect_host_and_network_observations(
        tenant="t", metric_source="host", net_source="net", state=state, now=NOW
    )
    assert len(metric) == 1 and metric[0].action == "saturation"
    assert metric[0].cpu_ratio is None and metric[0].memory_ratio == 0.98
    assert (
        not net
        and not state.last_success_by_source
        and state.consecutive_high_load == 0
    )
    assert state.consecutive_failures == {"host": 1, "net": 1}
