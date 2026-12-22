"""TITAN OMEGA VII (App 2/5): Live Grafana OSS v13.4.0 + Native PostgreSQL 16 Qualification (30 Scenarios).

Runs ONLY against a genuine running native Grafana v13.4.0 Linux binary backed by native PostgreSQL 16
plus two live local Prometheus-compatible HTTP datasources (grafana-primary-ds, grafana-aux-ds) and
OpsBlaze's complete PG16 titan_ingest + Alembic durable agentic investigation pipeline. Zero Docker.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.live_collector import (  # noqa: E402
    CollectorState,
    collect_grafana_observations,
    collect_host_and_network_observations,
    collect_log_file_observations,
    collect_postgres_observations,
    collector_freshness_report,
)
from scripts.titan_live_common import (  # noqa: E402
    LiveOpsBlazePipeline,
    adjudicate_live_scenario,
    forecast_collected_series,
    summarize_qualification,
)

GRAFANA_PIN = {
    "repository": "grafana/grafana",
    "release_tag": "v13.4.0",
    "commit_sha": "4382f47d9e675888cc1d547a3c6dd559b255a358",
    "architecture": "Go observability server + dashboard/query engine + external datasource proxy + native PostgreSQL 16",
}

GRAFANA_EDGES = [
    ["grafana-server", "grafana-postgres"],
    ["grafana-server", "grafana-primary-ds"],
    ["grafana-server", "grafana-aux-ds"],
]

FROZEN_SCENARIOS: list[dict[str, Any]] = [
    {"id": "GF01_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GF02_dashboard_create_and_search", "kind": "dashboard_ops", "count": 3, "expected_class": "normal", "expected_root": None},
    {"id": "GF03_concurrent_dashboard_queries_8", "kind": "concurrent_api", "requests": 8, "expected_class": "normal", "expected_root": None},
    {"id": "GF04_concurrent_dashboard_queries_20", "kind": "concurrent_api", "requests": 20, "expected_class": "normal", "expected_root": None},
    {"id": "GF05_normal_dashboard_growth", "kind": "dashboard_ops", "count": 5, "expected_class": "normal", "expected_root": None},
    {"id": "GF06_primary_datasource_down", "kind": "ds_down", "ds": "grafana-primary-ds", "expected_class": "operational_failure", "expected_root": "grafana-primary-ds"},
    {"id": "GF07_post_primary_ds_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GF08_primary_datasource_http500", "kind": "ds_500", "ds": "grafana-primary-ds", "expected_class": "operational_failure", "expected_root": "grafana-primary-ds"},
    {"id": "GF09_post_primary_500_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GF10_aux_datasource_down", "kind": "ds_down", "ds": "grafana-aux-ds", "expected_class": "operational_failure", "expected_root": "grafana-aux-ds"},
    {"id": "GF11_grafana_server_planned_restart_outage", "kind": "grafana_outage", "expected_class": "operational_failure", "expected_root": "grafana-server"},
    {"id": "GF12_post_grafana_restart_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GF13_grafana_postgres_maintenance_stop", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "grafana-postgres"},
    {"id": "GF14_post_postgres_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GF15_provisioning_reload_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "GF16_collector_unavailability_and_reload", "kind": "collector_gap", "stale_age_s": 145, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "GF17_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["grafana-api", "grafana-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GF18_multi_disjoint_aux_ds_and_alert_worker", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["grafana-aux-ds", "grafana-alert-worker"]},
    {"id": "GF19_grafana_app_error_log_burst", "kind": "app_error_log", "expected_class": "operational_failure", "expected_root": "grafana-server"},
    {"id": "GF20_benign_datasource_query_burst", "kind": "concurrent_api", "requests": 14, "expected_class": "normal", "expected_root": None},
    {"id": "GF21_second_primary_ds_outage", "kind": "ds_down", "ds": "grafana-primary-ds", "expected_class": "operational_failure", "expected_root": "grafana-primary-ds"},
    {"id": "GF22_second_grafana_server_outage", "kind": "grafana_outage", "expected_class": "operational_failure", "expected_root": "grafana-server"},
    {"id": "GF23_second_post_grafana_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GF24_second_postgres_outage", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "grafana-postgres"},
    {"id": "GF25_second_config_change_reload", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "GF26_second_collector_gap_recovery", "kind": "collector_gap", "stale_age_s": 155, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "GF27_second_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["grafana-pg", "grafana-api"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GF28_second_multi_disjoint_incidents", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["grafana-aux-ds", "grafana-alert-worker"]},
    {"id": "GF29_forecastable_query_workload_ramp", "kind": "workload_ramp", "steps": 36, "expected_class": "normal", "expected_root": None},
    {"id": "GF30_final_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]

FRESH_SCENARIOS: list[dict[str, Any]] = [
    {"id": "GFF01_fresh_dashboard_ops_and_query_burst_7", "kind": "concurrent_api", "requests": 7, "expected_class": "normal", "expected_root": None},
    {"id": "GFF02_fresh_dashboard_creation_cycle", "kind": "dashboard_ops", "expected_class": "normal", "expected_root": None},
    {"id": "GFF03_fresh_cascading_grafana_and_pg_root_is_pg", "kind": "cascade_pg_and_server", "expected_class": "operational_failure", "expected_root": "grafana-postgres"},
    {"id": "GFF04_fresh_post_cascade_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GFF05_fresh_triple_source_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["grafana-api", "grafana-pg", "grafana-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GFF06_fresh_host_net_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["grafana-host", "grafana-net", "grafana-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GFF07_fresh_disjoint_primary_ds_and_alert_worker", "kind": "multi_disjoint_primary_worker", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["grafana-primary-ds", "grafana-alert-worker"]},
    {"id": "GFF08_fresh_post_disjoint_primary_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GFF09_fresh_high_concurrency_queries_24", "kind": "concurrent_api", "requests": 24, "expected_class": "normal", "expected_root": None},
    {"id": "GFF10_fresh_disjoint_pg_and_alert_worker", "kind": "multi_disjoint_pg_worker", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["grafana-postgres", "grafana-alert-worker"]},
    {"id": "GFF11_fresh_provisioning_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "GFF12_fresh_post_config_query_burst_11", "kind": "concurrent_api", "requests": 11, "expected_class": "normal", "expected_root": None},
    {"id": "GFF13_fresh_long_collector_gap_245s", "kind": "collector_gap", "stale_age_s": 245, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "GFF14_fresh_aux_ds_http500_fault", "kind": "ds_500", "ds": "grafana-aux-ds", "expected_class": "operational_failure", "expected_root": "grafana-aux-ds"},
    {"id": "GFF15_fresh_post_aux_500_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GFF16_fresh_server_restart_and_postcond", "kind": "grafana_outage", "expected_class": "operational_failure", "expected_root": "grafana-server"},
    {"id": "GFF17_fresh_dashboard_ops_after_restart", "kind": "dashboard_ops", "expected_class": "normal", "expected_root": None},
    {"id": "GFF18_fresh_primary_ds_down_and_postcond", "kind": "ds_down", "ds": "grafana-primary-ds", "expected_class": "operational_failure", "expected_root": "grafana-primary-ds"},
    {"id": "GFF19_fresh_extended_query_ramp_44", "kind": "workload_ramp", "steps": 44, "expected_class": "normal", "expected_root": None},
    {"id": "GFF20_fresh_final_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]


class LocalPrometheusDatasourceAPI:
    """Real local HTTP Prometheus API responder so Grafana datasource health & queries work natively."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.fail_500 = False
        self.queries = 0
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        if self._server is None:
            self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            req_line = head.decode("latin1", errors="replace").splitlines()[0]
            self.queries += 1
            if self.fail_500:
                body = b'{"status":"error","errorType":"internal","error":"upstream datasource 500"}\n'
                resp = b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n" + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            elif "/api/v1/status/buildinfo" in req_line:
                body = b'{"status":"success","data":{"version":"2.55.1"}}\n'
                resp = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n" + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            else:
                body = json.dumps({
                    "status": "success",
                    "data": {"resultType": "vector", "result": [{"metric": {"__name__": "up"}, "value": [int(time.time()), "1"]}]},
                }).encode("utf-8")
                resp = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n" + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            writer.write(resp)
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass


async def _wait_grafana_ready(url: str, timeout_s: float = 45.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=url, timeout=3.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/api/health")
                if r.status_code == 200 and (r.json() or {}).get("database") == "ok":
                    return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.5)
    raise RuntimeError("Grafana did not become ready within timeout")


def _pg_ctl_cmd(pg_bin: Path, pg_data: Path, port: int, log_file: Path, action: str) -> None:
    if action == "stop":
        subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-m", "fast", "stop"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-l", str(log_file), "-o", f"-h 127.0.0.1 -p {port} -k {pg_data}", "start"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


def _start_grafana(grafana_home: Path, cfg_path: Path, log_path: Path) -> subprocess.Popen:
    fh = log_path.open("ab")
    proc = subprocess.Popen(
        [str(grafana_home / "bin/grafana"), "server", "--homepath", str(grafana_home), "--config", str(cfg_path)],
        cwd=str(grafana_home), stdout=fh, stderr=subprocess.STDOUT,
    )
    proc._log_fh = fh  # type: ignore[attr-defined]
    return proc


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    fh = getattr(proc, "_log_fh", None)
    if fh is not None:
        fh.close()


async def main() -> None:
    grafana_home = Path(os.environ["GRAFANA_HOME"])
    grafana_work = Path(os.environ["GRAFANA_WORK_DIR"])
    grafana_ini = Path(os.environ["GRAFANA_INI"])
    grafana_url = os.environ.get("GRAFANA_URL", "http://127.0.0.1:13001")
    grafana_admin_pass = os.environ["GRAFANA_ADMIN_PASSWORD"]
    grafana_pg_dsn = os.environ["GRAFANA_PG_DSN"]
    grafana_pg_data = Path(os.environ["GRAFANA_PG_DATA"])
    grafana_pg_port = int(os.environ["GRAFANA_PG_PORT"])
    pg_bin = Path(os.environ.get("PG_BIN", "/usr/lib/postgresql/16/bin"))
    obs_host = os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1")
    obs_port = int(os.environ.get("OPSBLAZE_PG_PORT", "55438"))
    obs_db = os.environ.get("OPSBLAZE_PG_DB", "opsblaze_grafana")
    out_path = Path(os.environ.get("TITAN_OUT_JSON", str(ROOT / "ci-artifacts/TITAN_LIVE_GRAFANA_QUALIFICATION.json")))
    run_phase = os.environ.get("TITAN_RUN_PHASE", "initial_baseline")

    tenant = "live-grafana-qual"
    expected_sources = ["grafana-api", "grafana-pg", "grafana-logs", "grafana-host", "grafana-net"]
    all_assets = ["grafana-server", "grafana-postgres", "grafana-primary-ds", "grafana-aux-ds", "grafana-alert-worker"]

    pipeline = LiveOpsBlazePipeline(
        tenant=tenant, pg_host=obs_host, pg_port=obs_port, pg_db=obs_db,
        edges=GRAFANA_EDGES,
        sources={
            "grafana-api": ("metric", all_assets),
            "grafana-pg": ("metric", ["grafana-postgres"]),
            "grafana-logs": ("log", all_assets),
            "grafana-host": ("metric", all_assets),
            "grafana-net": ("network", all_assets),
        },
    )
    await pipeline.initialize()

    primary_ds = LocalPrometheusDatasourceAPI(19101)
    aux_ds = LocalPrometheusDatasourceAPI(19102)
    await primary_ds.start()
    await aux_ds.start()

    gf_log = grafana_work / "grafana.log"
    worker_log = grafana_work / "alert_worker.log"
    gf_log.touch()
    worker_log.touch()

    gf_proc: subprocess.Popen | None = _start_grafana(grafana_home, grafana_ini, gf_log)
    await _wait_grafana_ready(grafana_url)

    auth = ("admin", grafana_admin_pass)
    ds_uids: dict[str, str] = {}
    async with httpx.AsyncClient(base_url=grafana_url, auth=auth, timeout=10.0) as client:
        for ds_asset, port in (("grafana-primary-ds", 19101), ("grafana-aux-ds", 19102)):
            r_ds = await client.post("/api/datasources", json={
                "name": ds_asset,
                "type": "prometheus",
                "access": "proxy",
                "url": f"http://127.0.0.1:{port}",
                "isDefault": ds_asset == "grafana-primary-ds",
            })
            assert r_ds.status_code in (200, 201), f"Datasource create failed: {r_ds.status_code} {r_ds.text}"
            ds_uids[ds_asset] = (r_ds.json().get("datasource") or r_ds.json())["uid"]

    state_file = grafana_work / "collector_state.json"
    state = CollectorState()
    api_latencies: list[float] = []
    pg_latencies: list[float] = []
    dash_counter = 0

    collect_log_file_observations(
        {"grafana-server": gf_log, "grafana-alert-worker": worker_log},
        tenant=tenant, source="grafana-logs", state=state,
    )
    state.save(state_file)

    async def _collect_cycle(*, skip_sources: set[str] | None = None, now: datetime | None = None) -> tuple[dict[str, list[Any]], dict[str, Any]]:
        skip = skip_sources or set()
        ts = (now or datetime.now(UTC)).replace(microsecond=0)
        by_src: dict[str, list[Any]] = {s: [] for s in expected_sources}
        snaps: dict[str, Any] = {}
        if "grafana-api" not in skip:
            evs, sn = await collect_grafana_observations(
                grafana_url, tenant=tenant, source="grafana-api", state=state,
                auth=auth, datasource_uids=ds_uids, now=ts,
            )
            by_src["grafana-api"] = evs
            snaps["api"] = sn
            if sn.get("api_latency_ms") is not None:
                api_latencies.append(float(sn["api_latency_ms"]))
        if "grafana-pg" not in skip:
            evs, sn = await collect_postgres_observations(
                grafana_pg_dsn, tenant=tenant, source="grafana-pg", state=state,
                asset="grafana-postgres", now=ts,
            )
            by_src["grafana-pg"] = evs
            snaps["pg"] = sn
            if sn.get("query_latency_ms") is not None:
                pg_latencies.append(float(sn["query_latency_ms"]))
        if "grafana-logs" not in skip:
            evs, cnts = collect_log_file_observations(
                {"grafana-server": gf_log, "grafana-alert-worker": worker_log},
                tenant=tenant, source="grafana-logs", state=state, now=ts,
            )
            by_src["grafana-logs"] = evs
            snaps["logs"] = cnts
        if "grafana-host" not in skip and "grafana-net" not in skip:
            pids = [gf_proc.pid] if (gf_proc and gf_proc.poll() is None) else [os.getpid()]
            me, ne, hs = collect_host_and_network_observations(
                tenant=tenant, metric_source="grafana-host", net_source="grafana-net",
                state=state, pids=pids, ports={13001, grafana_pg_port},
                metric_asset="grafana-server", net_asset="grafana-server",
                peer_asset="grafana-postgres", now=ts,
            )
            by_src["grafana-host"] = me
            by_src["grafana-net"] = ne
            snaps["host"] = hs
        state.save(state_file)
        return by_src, snaps

    suite_name = os.environ.get("TITAN_SCENARIO_SUITE", "regression")
    active_scenarios = FRESH_SCENARIOS if suite_name == "fresh" else FROZEN_SCENARIOS
    records: list[dict[str, Any]] = []
    ds_map = {"grafana-primary-ds": primary_ds, "grafana-aux-ds": aux_ds}
    try:
        async with httpx.AsyncClient(base_url=grafana_url, auth=auth, timeout=10.0) as api_client:
            for spec in active_scenarios:
                sid = spec["id"]
                kind = spec["kind"]
                incident_t0 = time.perf_counter()
                outage_freshness = None
                dup_replays = 0
                skip_sources: set[str] = set()
                recovery_postcond: bool | None = None
                scenario_now = datetime.now(UTC).replace(microsecond=0)

                if kind == "healthy":
                    await api_client.get("/api/health")
                elif kind == "dashboard_ops":
                    for _ in range(int(spec.get("count", 2))):
                        dash_counter += 1
                        rd = await api_client.post("/api/dashboards/db", json={
                            "dashboard": {"title": f"Qual Dashboard {dash_counter}", "panels": [], "schemaVersion": 39},
                            "overwrite": True,
                        })
                        assert rd.status_code == 200
                    await api_client.get("/api/search")
                elif kind == "concurrent_api":
                    n_req = int(spec["requests"])
                    await asyncio.gather(*(api_client.get("/api/search") for _ in range(n_req)))
                elif kind == "workload_ramp":
                    for step in range(int(spec["steps"])):
                        tw = time.perf_counter()
                        await api_client.get("/api/search", params={"limit": 5 + (step % 10)})
                        api_latencies.append(round((time.perf_counter() - tw) * 1000.0, 2))
                elif kind == "ds_down":
                    tgt = ds_map[spec["ds"]]
                    await tgt.stop()
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    await tgt.start()
                    r_rec = await api_client.get(f"/api/datasources/uid/{ds_uids[spec['ds']]}/health")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "ds_500":
                    tgt = ds_map[spec["ds"]]
                    tgt.fail_500 = True
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    tgt.fail_500 = False
                    r_rec = await api_client.get(f"/api/datasources/uid/{ds_uids[spec['ds']]}/health")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "grafana_outage":
                    _stop_proc(gf_proc)
                    gf_proc = None
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    gf_proc = _start_grafana(grafana_home, grafana_ini, gf_log)
                    await _wait_grafana_ready(grafana_url)
                    r_rec = await api_client.get("/api/org")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"grafana-server": gf_log}, tenant=tenant, source="grafana-logs", state=state)
                elif kind in ("pg_outage", "cascade_pg_and_server"):
                    _pg_ctl_cmd(pg_bin, grafana_pg_data, grafana_pg_port, grafana_work / "gf_pg.log", "stop")
                    if kind == "cascade_pg_and_server":
                        with gf_log.open("a", encoding="utf-8") as lf:
                            lf.write(f"{scenario_now.isoformat()} ERROR [grafana-server] sqlstore connection refused\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, grafana_pg_data, grafana_pg_port, grafana_work / "gf_pg.log", "start")
                    await _wait_grafana_ready(grafana_url)
                    r_rec = await api_client.get("/api/org")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"grafana-server": gf_log}, tenant=tenant, source="grafana-logs", state=state)
                elif kind == "app_error_log":
                    with gf_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [grafana-server] dashboard render worker timeout\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "config_change":
                    await api_client.post("/api/admin/provisioning/dashboards/reload")
                    with gf_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} INFO Completed loading of configuration file provisioning reload config_change\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "collector_gap":
                    stale_age = int(spec["stale_age_s"])
                    outage_freshness = collector_freshness_report(state, expected_sources, now=scenario_now + timedelta(seconds=stale_age))
                    reloaded = CollectorState.load(state_file)
                    state.log_offsets = reloaded.log_offsets
                    state.seen_event_ids = reloaded.seen_event_ids
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    re_acc = await pipeline.ingest_by_source(by_src)
                    dup_replays = re_acc
                    if re_acc == 0:
                        pipeline.duplicate_replays_verified += 1
                    r_rec = await api_client.get("/api/org")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "missing_telemetry":
                    drop = set(spec["drop_sources"])
                    skip_sources = drop
                    for d_src in drop:
                        state.last_success_by_source.pop(d_src, None)
                    by_src, _ = await _collect_cycle(skip_sources=drop, now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "multi_disjoint":
                    aux_ds.fail_500 = True
                    with worker_log.open("a", encoding="utf-8") as wf:
                        wf.write(f"{scenario_now.isoformat()} ERROR [grafana-alert-worker] notification channel delivery failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    aux_ds.fail_500 = False
                elif kind == "multi_disjoint_primary_worker":
                    primary_ds.fail_500 = True
                    with worker_log.open("a", encoding="utf-8") as wf:
                        wf.write(f"{scenario_now.isoformat()} ERROR [grafana-alert-worker] alert rule evaluation failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    primary_ds.fail_500 = False
                elif kind == "multi_disjoint_pg_worker":
                    _pg_ctl_cmd(pg_bin, grafana_pg_data, grafana_pg_port, grafana_work / "gf_pg.log", "stop")
                    with worker_log.open("a", encoding="utf-8") as wf:
                        wf.write(f"{scenario_now.isoformat()} ERROR [grafana-alert-worker] alert notifier queue timeout\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, grafana_pg_data, grafana_pg_port, grafana_work / "gf_pg.log", "start")
                    await _wait_grafana_ready(grafana_url)
                    r_rec = await api_client.get("/api/org")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"grafana-server": gf_log}, tenant=tenant, source="grafana-logs", state=state)

                if kind in ("healthy", "dashboard_ops", "concurrent_api", "workload_ramp"):
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                freshness = collector_freshness_report(state, expected_sources, now=scenario_now)
                pipe_out = await pipeline.run_scenario_pipeline(
                    scenario_id=sid, consumer="grafana-qual-consumer", freshness=freshness,
                    incident_started_monotonic=incident_t0,
                )
                adj = adjudicate_live_scenario(
                    spec, pipe_out, freshness,
                    outage_freshness=outage_freshness, duplicate_replay_count=dup_replays,
                    recovery_postcondition_verified=recovery_postcond,
                )
                records.append({
                    "scenario_id": sid, "kind": kind,
                    "expected_class": spec["expected_class"], "expected_root": spec.get("expected_root"),
                    "expected_roots": spec.get("expected_roots"),
                    "events_analyzed": pipe_out["events_analyzed"],
                    "simple_threshold_alarm": pipe_out["simple_threshold_alarm"],
                    "fixed_rule_top1": pipe_out["fixed_rule_top1"],
                    "durable_agentic": pipe_out["durable_agentic"],
                    "internal_analysis_latency_ms": pipe_out["internal_analysis_latency_ms"],
                    "incident_to_alert_latency_ms": pipe_out["incident_to_alert_latency_ms"],
                    "detection_latency_ms": pipe_out["detection_latency_ms"],
                    **adj,
                })
                if skip_sources:
                    by_fix, _ = await _collect_cycle(now=datetime.now(UTC).replace(microsecond=0))
                    await pipeline.ingest_by_source(by_fix)
                    await pipeline.run_scenario_pipeline(
                        scenario_id=f"{sid}-cleanup", consumer="grafana-qual-consumer",
                        freshness=collector_freshness_report(state, expected_sources, now=datetime.now(UTC)),
                    )
    finally:
        _stop_proc(gf_proc)
        await primary_ds.stop()
        await aux_ds.stop()
        perf = await pipeline.close()

    bin_sha = hashlib.sha256((grafana_home / "bin/grafana").read_bytes()).hexdigest()
    fc = forecast_collected_series({"grafana_api_latency_ms": api_latencies, "grafana_pg_latency_ms": pg_latencies})
    report = summarize_qualification(
        app_pin=GRAFANA_PIN, scenario_records=records, forecasting_results=fc, perf_summary=perf,
        active_components=[
            "grafana-v13.4.0-oss-server",
            "grafana-native-postgresql-16",
            "grafana-primary-ds",
            "grafana-aux-ds",
            "opsblaze-native-pg16-titan-ingest",
            "opsblaze-durable-pg16-agentic-control-plane",
        ],
        run_phase=run_phase,
        extra_metadata={
            "os": platform.platform(), "python": platform.python_version(),
            "binary_sha256": bin_sha, "scenario_suite": suite_name,
            "min_scenarios_required": 20 if suite_name == "fresh" else 30,
        },
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Grafana Live Qualification ({run_phase}): "
        f"{report['summary']['total_passed']}/{report['summary']['total_scenarios']} passed "
        f"(qualified={report['qualification_passed']}, "
        f"RCA Top-1={report['intelligence_dimensions']['root_cause_analysis']['top1_accuracy']})"
    )
    if os.environ.get("TITAN_STRICT_EXIT", "0") == "1" and not report["qualification_passed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    asyncio.run(main())
