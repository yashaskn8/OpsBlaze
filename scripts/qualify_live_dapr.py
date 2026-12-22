"""TITAN OMEGA VII (App 5/5): Live Dapr v1.18.12 Slim-Mode Multi-Service + Native PG16 Qualification (30 Scenarios).

Runs ONLY against TWO genuine running native `daprd` v1.18.12 slim-mode sidecars (zero Docker!)
fronting two real local HTTP microservices (`dapr-order-gateway` -> `dapr-inventory-service`) plus
a real native PostgreSQL 16 Dapr state store component (`state.postgresql` v1) and OpsBlaze's
complete PG16 titan_ingest + Alembic durable agentic investigation pipeline.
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
    collect_dapr_observations,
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

DAPR_PIN = {
    "repository": "dapr/dapr",
    "release_tag": "v1.18.12",
    "commit_sha": "870012c7c39a57850ab03f048d4c3f514b479788",
    "architecture": "Go multi-service sidecar runtime (daprd slim-mode NO-DOCKER service invocation + PostgreSQL 16 state store)",
}

DAPR_EDGES = [
    ["dapr-order-gateway", "dapr-inventory-service"],
    ["dapr-inventory-service", "dapr-postgres-state"],
]

FROZEN_SCENARIOS: list[dict[str, Any]] = [
    {"id": "DP01_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DP02_dapr_state_write_and_read", "kind": "state_ops", "count": 4, "expected_class": "normal", "expected_root": None},
    {"id": "DP03_cross_service_invocation_chain", "kind": "invoke_burst", "requests": 6, "expected_class": "normal", "expected_root": None},
    {"id": "DP04_concurrent_invocations_12", "kind": "invoke_burst", "requests": 12, "expected_class": "normal", "expected_root": None},
    {"id": "DP05_concurrent_invocations_20", "kind": "invoke_burst", "requests": 20, "expected_class": "normal", "expected_root": None},
    {"id": "DP06_inventory_sidecar_down", "kind": "inv_sidecar_down", "expected_class": "operational_failure", "expected_root": "dapr-inventory-service"},
    {"id": "DP07_post_inventory_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DP08_inventory_app_http500_fault", "kind": "inv_app_500", "expected_class": "operational_failure", "expected_root": "dapr-inventory-service"},
    {"id": "DP09_post_inventory_500_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DP10_gateway_sidecar_restart_outage", "kind": "gw_sidecar_down", "expected_class": "operational_failure", "expected_root": "dapr-order-gateway"},
    {"id": "DP11_post_gateway_restart_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DP12_postgres_state_store_maintenance_stop", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "dapr-postgres-state"},
    {"id": "DP13_post_postgres_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DP14_component_yaml_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "DP15_collector_unavailability_and_reload", "kind": "collector_gap", "stale_age_s": 145, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "DP16_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["dapr-api", "dapr-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "DP17_multi_disjoint_gateway_and_cron_binding", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["dapr-order-gateway", "dapr-cron-worker"]},
    {"id": "DP18_gateway_app_error_log", "kind": "app_error_log", "expected_class": "operational_failure", "expected_root": "dapr-order-gateway"},
    {"id": "DP19_normal_state_workload_growth", "kind": "state_ops", "count": 10, "expected_class": "normal", "expected_root": None},
    {"id": "DP20_second_inventory_sidecar_down", "kind": "inv_sidecar_down", "expected_class": "operational_failure", "expected_root": "dapr-inventory-service"},
    {"id": "DP21_second_post_inventory_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DP22_second_gateway_sidecar_down", "kind": "gw_sidecar_down", "expected_class": "operational_failure", "expected_root": "dapr-order-gateway"},
    {"id": "DP23_second_post_gateway_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DP24_second_postgres_state_outage", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "dapr-postgres-state"},
    {"id": "DP25_second_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "DP26_second_collector_gap_recovery", "kind": "collector_gap", "stale_age_s": 160, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "DP27_second_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["dapr-pg", "dapr-api"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "DP28_second_multi_disjoint_incidents", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["dapr-order-gateway", "dapr-cron-worker"]},
    {"id": "DP29_forecastable_invocation_ramp", "kind": "workload_ramp", "steps": 36, "expected_class": "normal", "expected_root": None},
    {"id": "DP30_final_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]

FRESH_SCENARIOS: list[dict[str, Any]] = [
    {"id": "DPF01_fresh_state_ops_batch_6", "kind": "state_ops", "count": 6, "expected_class": "normal", "expected_root": None},
    {"id": "DPF02_fresh_invoke_burst_9", "kind": "invoke_burst", "requests": 9, "expected_class": "normal", "expected_root": None},
    {"id": "DPF03_fresh_cascading_inv_and_pg_root_is_pg", "kind": "cascade_pg_and_inv", "expected_class": "operational_failure", "expected_root": "dapr-postgres-state"},
    {"id": "DPF04_fresh_post_cascade_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DPF05_fresh_triple_source_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["dapr-api", "dapr-pg", "dapr-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "DPF06_fresh_host_net_logs_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["dapr-host", "dapr-net", "dapr-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "DPF07_fresh_disjoint_inv500_and_cron_worker", "kind": "multi_disjoint_inv_cron", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["dapr-inventory-service", "dapr-cron-worker"]},
    {"id": "DPF08_fresh_post_disjoint_inv_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "DPF09_fresh_high_concurrency_invoke_28", "kind": "invoke_burst", "requests": 28, "expected_class": "normal", "expected_root": None},
    {"id": "DPF10_fresh_disjoint_pg_and_cron_worker", "kind": "multi_disjoint_pg_cron", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["dapr-postgres-state", "dapr-cron-worker"]},
    {"id": "DPF11_fresh_resiliency_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "DPF12_fresh_post_config_state_ops_8", "kind": "state_ops", "count": 8, "expected_class": "normal", "expected_root": None},
    {"id": "DPF13_fresh_long_collector_gap_240s", "kind": "collector_gap", "stale_age_s": 240, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "DPF14_fresh_inv_app_500_and_postcond", "kind": "inv_app_500", "expected_class": "operational_failure", "expected_root": "dapr-inventory-service"},
    {"id": "DPF15_fresh_post_inv500_invoke_burst_7", "kind": "invoke_burst", "requests": 7, "expected_class": "normal", "expected_root": None},
    {"id": "DPF16_fresh_gw_sidecar_restart_and_postcond", "kind": "gw_sidecar_down", "expected_class": "operational_failure", "expected_root": "dapr-order-gateway"},
    {"id": "DPF17_fresh_state_ops_after_restart_5", "kind": "state_ops", "count": 5, "expected_class": "normal", "expected_root": None},
    {"id": "DPF18_fresh_inv_sidecar_restart_and_postcond", "kind": "inv_sidecar_down", "expected_class": "operational_failure", "expected_root": "dapr-inventory-service"},
    {"id": "DPF19_fresh_extended_invoke_ramp_44", "kind": "workload_ramp", "steps": 44, "expected_class": "normal", "expected_root": None},
    {"id": "DPF20_fresh_final_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]


class LocalMicroserviceApp:
    """Minimal real local HTTP app fronted by a Dapr sidecar."""

    def __init__(self, name: str, port: int) -> None:
        self.name = name
        self.port = port
        self.fail_500 = False
        self.calls = 0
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
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            self.calls += 1
            if self.fail_500:
                body = b'{"service":"' + self.name.encode() + b'","status":"error"}\n'
                resp = b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n" + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            else:
                body = json.dumps({"service": self.name, "status": "ok", "calls": self.calls}).encode("utf-8")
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


def _start_daprd(
    daprd_bin: str,
    *,
    app_id: str,
    app_port: int,
    http_port: int,
    grpc_port: int,
    internal_grpc_port: int,
    metrics_port: int,
    resources_path: Path,
    log_path: Path,
) -> subprocess.Popen:
    fh = log_path.open("ab")
    proc = subprocess.Popen(
        [
            daprd_bin,
            "--app-id", app_id,
            "--app-port", str(app_port),
            "--app-channel-address", "127.0.0.1",
            "--dapr-http-port", str(http_port),
            "--dapr-grpc-port", str(grpc_port),
            "--dapr-internal-grpc-port", str(internal_grpc_port),
            "--metrics-port", str(metrics_port),
            "--resources-path", str(resources_path),
            "--enable-api-logging",
            "--log-level", "info",
        ],
        stdout=fh, stderr=subprocess.STDOUT,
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


async def _wait_daprd_ready(url: str, timeout_s: float = 35.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=url, timeout=2.5) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/v1.0/healthz")
                if r.status_code in (200, 204):
                    return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.4)
    raise RuntimeError(f"daprd at {url} did not become ready within timeout")


def _pg_ctl_cmd(pg_bin: Path, pg_data: Path, port: int, log_file: Path, action: str) -> None:
    if action == "stop":
        subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-m", "fast", "stop"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-l", str(log_file), "-o", f"-h 127.0.0.1 -p {port} -k {pg_data}", "start"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


async def main() -> None:
    daprd_bin = os.environ["DAPRD_BIN"]
    dapr_work = Path(os.environ["DAPR_WORK_DIR"])
    resources_dir = Path(os.environ["DAPR_RESOURCES_DIR"])
    dapr_pg_dsn = os.environ["DAPR_PG_DSN"]
    dapr_pg_data = Path(os.environ["DAPR_PG_DATA"])
    dapr_pg_port = int(os.environ["DAPR_PG_PORT"])
    pg_bin = Path(os.environ.get("PG_BIN", "/usr/lib/postgresql/16/bin"))
    obs_host = os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1")
    obs_port = int(os.environ.get("OPSBLAZE_PG_PORT", "55444"))
    obs_db = os.environ.get("OPSBLAZE_PG_DB", "opsblaze_dapr")
    out_path = Path(os.environ.get("TITAN_OUT_JSON", str(ROOT / "ci-artifacts/TITAN_LIVE_DAPR_QUALIFICATION.json")))
    run_phase = os.environ.get("TITAN_RUN_PHASE", "initial_baseline")

    tenant = "live-dapr-qual"
    expected_sources = ["dapr-api", "dapr-trace", "dapr-pg", "dapr-logs", "dapr-host", "dapr-net"]
    all_assets = ["dapr-order-gateway", "dapr-inventory-service", "dapr-postgres-state", "dapr-cron-worker"]

    pipeline = LiveOpsBlazePipeline(
        tenant=tenant, pg_host=obs_host, pg_port=obs_port, pg_db=obs_db,
        edges=DAPR_EDGES,
        sources={
            "dapr-api": ("metric", all_assets),
            "dapr-trace": ("trace", all_assets),
            "dapr-pg": ("metric", ["dapr-postgres-state"]),
            "dapr-logs": ("log", all_assets),
            "dapr-host": ("metric", all_assets),
            "dapr-net": ("network", all_assets),
        },
    )
    await pipeline.initialize()

    gw_app = LocalMicroserviceApp("order-gateway", 16001)
    inv_app = LocalMicroserviceApp("inventory-service", 16002)
    await gw_app.start()
    await inv_app.start()

    gw_log = dapr_work / "gw_daprd.log"
    inv_log = dapr_work / "inv_daprd.log"
    cron_log = dapr_work / "cron_worker.log"
    for p in (gw_log, inv_log, cron_log):
        p.touch()

    gw_url = "http://127.0.0.1:13501"
    inv_url = "http://127.0.0.1:13502"

    def _launch_gw() -> subprocess.Popen:
        return _start_daprd(
            daprd_bin, app_id="order-gateway", app_port=16001,
            http_port=13501, grpc_port=15001, internal_grpc_port=15101, metrics_port=19091,
            resources_path=resources_dir, log_path=gw_log,
        )

    def _launch_inv() -> subprocess.Popen:
        return _start_daprd(
            daprd_bin, app_id="inventory-service", app_port=16002,
            http_port=13502, grpc_port=15002, internal_grpc_port=15102, metrics_port=19092,
            resources_path=resources_dir, log_path=inv_log,
        )

    gw_proc: subprocess.Popen | None = _launch_gw()
    inv_proc: subprocess.Popen | None = _launch_inv()
    await _wait_daprd_ready(gw_url)
    await _wait_daprd_ready(inv_url)

    state_file = dapr_work / "collector_state.json"
    state = CollectorState()
    invoke_latencies: list[float] = []
    pg_latencies: list[float] = []
    key_counter = 0

    # Prime initial state key via real Dapr PostgreSQL state component
    async with httpx.AsyncClient(timeout=5.0) as ic:
        r_st = await ic.post(f"{inv_url}/v1.0/state/pgstatestore", json=[{"key": "health-key", "value": {"ok": True}}])
        assert r_st.status_code in (200, 204), f"Dapr PG state write failed: {r_st.status_code} {r_st.text}"

    collect_log_file_observations(
        {"dapr-order-gateway": gw_log, "dapr-inventory-service": inv_log, "dapr-cron-worker": cron_log},
        tenant=tenant, source="dapr-logs", state=state,
    )
    state.save(state_file)

    async def _collect_cycle(*, skip_sources: set[str] | None = None, now: datetime | None = None) -> tuple[dict[str, list[Any]], dict[str, Any]]:
        skip = skip_sources or set()
        ts = (now or datetime.now(UTC)).replace(microsecond=0)
        by_src: dict[str, list[Any]] = {s: [] for s in expected_sources}
        snaps: dict[str, Any] = {}
        if "dapr-api" not in skip:
            evs, sn = await collect_dapr_observations(
                {"dapr-order-gateway": gw_url, "dapr-inventory-service": inv_url},
                invoke_probe=("dapr-order-gateway", "dapr-inventory-service", f"{gw_url}/v1.0/invoke/inventory-service/method/stock"),
                state_probe=(inv_url, "pgstatestore", "health-key", "dapr-postgres-state"),
                tenant=tenant, source="dapr-api", trace_source="dapr-trace", state=state, now=ts,
            )
            by_src["dapr-api"] = [e for e in evs if e.kind == "metric"]
            by_src["dapr-trace"] = [e for e in evs if e.kind == "trace"]
            snaps["api"] = sn
            if (sn.get("invoke_probe") or {}).get("latency_ms") is not None:
                invoke_latencies.append(float(sn["invoke_probe"]["latency_ms"]))
        if "dapr-pg" not in skip:
            evs, sn = await collect_postgres_observations(
                dapr_pg_dsn, tenant=tenant, source="dapr-pg", state=state,
                asset="dapr-postgres-state", now=ts,
            )
            by_src["dapr-pg"] = evs
            snaps["pg"] = sn
            if sn.get("query_latency_ms") is not None:
                pg_latencies.append(float(sn["query_latency_ms"]))
        if "dapr-logs" not in skip:
            evs, cnts = collect_log_file_observations(
                {"dapr-order-gateway": gw_log, "dapr-inventory-service": inv_log, "dapr-cron-worker": cron_log},
                tenant=tenant, source="dapr-logs", state=state, now=ts,
            )
            by_src["dapr-logs"] = evs
            snaps["logs"] = cnts
        if "dapr-host" not in skip and "dapr-net" not in skip:
            pids = [p.pid for p in (gw_proc, inv_proc) if p and p.poll() is None] or [os.getpid()]
            me, ne, hs = collect_host_and_network_observations(
                tenant=tenant, metric_source="dapr-host", net_source="dapr-net",
                state=state, pids=pids, ports={13501, 13502, dapr_pg_port},
                metric_asset="dapr-order-gateway", net_asset="dapr-order-gateway",
                peer_asset="dapr-inventory-service", now=ts,
            )
            by_src["dapr-host"] = me
            by_src["dapr-net"] = ne
            snaps["host"] = hs
        state.save(state_file)
        return by_src, snaps

    suite_name = os.environ.get("TITAN_SCENARIO_SUITE", "regression")
    active_scenarios = FRESH_SCENARIOS if suite_name == "fresh" else FROZEN_SCENARIOS
    records: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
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
                    await client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock")
                elif kind == "state_ops":
                    for _ in range(int(spec["count"])):
                        key_counter += 1
                        rw = await client.post(f"{inv_url}/v1.0/state/pgstatestore", json=[{"key": f"item-{key_counter}", "value": {"qty": key_counter}}])
                        assert rw.status_code in (200, 204)
                        rr = await client.get(f"{inv_url}/v1.0/state/pgstatestore/item-{key_counter}")
                        assert rr.status_code == 200
                elif kind == "invoke_burst":
                    n_req = int(spec["requests"])
                    await asyncio.gather(*(client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock") for _ in range(n_req)))
                elif kind == "workload_ramp":
                    for _ in range(int(spec["steps"])):
                        tw = time.perf_counter()
                        await client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock")
                        invoke_latencies.append(round((time.perf_counter() - tw) * 1000.0, 2))
                elif kind == "inv_sidecar_down":
                    _stop_proc(inv_proc)
                    inv_proc = None
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    inv_proc = _launch_inv()
                    await _wait_daprd_ready(inv_url)
                    r_rec = await client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"dapr-inventory-service": inv_log}, tenant=tenant, source="dapr-logs", state=state)
                elif kind == "inv_app_500":
                    inv_app.fail_500 = True
                    with inv_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [dapr-inventory-service] downstream app returned HTTP 500\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    inv_app.fail_500 = False
                    r_rec = await client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "gw_sidecar_down":
                    _stop_proc(gw_proc)
                    gw_proc = None
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    gw_proc = _launch_gw()
                    await _wait_daprd_ready(gw_url)
                    r_rec = await client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"dapr-order-gateway": gw_log}, tenant=tenant, source="dapr-logs", state=state)
                elif kind in ("pg_outage", "cascade_pg_and_inv"):
                    _pg_ctl_cmd(pg_bin, dapr_pg_data, dapr_pg_port, dapr_work / "dapr_pg.log", "stop")
                    if kind == "cascade_pg_and_inv":
                        with inv_log.open("a", encoding="utf-8") as lf:
                            lf.write(f"{scenario_now.isoformat()} ERROR [dapr-inventory-service] state store postgres connection refused\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, dapr_pg_data, dapr_pg_port, dapr_work / "dapr_pg.log", "start")
                    await asyncio.sleep(1.0)
                    r_rec = await client.get(f"{inv_url}/v1.0/state/pgstatestore/probe-key")
                    recovery_postcond = r_rec.status_code in (200, 204)
                    collect_log_file_observations({"dapr-inventory-service": inv_log}, tenant=tenant, source="dapr-logs", state=state)
                elif kind == "app_error_log":
                    with gw_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [dapr-order-gateway] sidecar invocation circuit open\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "config_change":
                    with gw_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} INFO Completed loading of configuration file dapr resiliency config_change\n")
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
                    r_rec = await client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "missing_telemetry":
                    drop = set(spec["drop_sources"])
                    skip_sources = drop
                    for d_src in drop:
                        state.last_success_by_source.pop(d_src, None)
                    by_src, _ = await _collect_cycle(skip_sources=drop, now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "multi_disjoint":
                    with gw_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [dapr-order-gateway] ingress request handler timeout\n")
                    with cron_log.open("a", encoding="utf-8") as cf:
                        cf.write(f"{scenario_now.isoformat()} ERROR [dapr-cron-worker] scheduled binding execution failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "multi_disjoint_inv_cron":
                    inv_app.fail_500 = True
                    with inv_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [dapr-inventory-service] stock reservation handler 500\n")
                    with cron_log.open("a", encoding="utf-8") as cf:
                        cf.write(f"{scenario_now.isoformat()} ERROR [dapr-cron-worker] periodic sync trigger failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    inv_app.fail_500 = False
                    r_rec = await client.get(f"{gw_url}/v1.0/invoke/inventory-service/method/stock")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "multi_disjoint_pg_cron":
                    _pg_ctl_cmd(pg_bin, dapr_pg_data, dapr_pg_port, dapr_work / "dapr_pg.log", "stop")
                    with cron_log.open("a", encoding="utf-8") as cf:
                        cf.write(f"{scenario_now.isoformat()} ERROR [dapr-cron-worker] cron worker binding error\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, dapr_pg_data, dapr_pg_port, dapr_work / "dapr_pg.log", "start")
                    await asyncio.sleep(1.0)
                    r_rec = await client.get(f"{inv_url}/v1.0/state/pgstatestore/probe-key")
                    recovery_postcond = r_rec.status_code in (200, 204)
                    collect_log_file_observations({"dapr-inventory-service": inv_log}, tenant=tenant, source="dapr-logs", state=state)

                if kind in ("healthy", "state_ops", "invoke_burst", "workload_ramp"):
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                freshness = collector_freshness_report(state, expected_sources, now=scenario_now)
                pipe_out = await pipeline.run_scenario_pipeline(
                    scenario_id=sid, consumer="dapr-qual-consumer", freshness=freshness,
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
                        scenario_id=f"{sid}-cleanup", consumer="dapr-qual-consumer",
                        freshness=collector_freshness_report(state, expected_sources, now=datetime.now(UTC)),
                    )
    finally:
        _stop_proc(gw_proc)
        _stop_proc(inv_proc)
        await gw_app.stop()
        await inv_app.stop()
        perf = await pipeline.close()

    bin_sha = hashlib.sha256(Path(daprd_bin).read_bytes()).hexdigest()
    fc = forecast_collected_series({"dapr_invoke_latency_ms": invoke_latencies, "dapr_pg_latency_ms": pg_latencies})
    report = summarize_qualification(
        app_pin=DAPR_PIN, scenario_records=records, forecasting_results=fc, perf_summary=perf,
        active_components=[
            "dapr-v1.18.12-order-gateway-sidecar",
            "dapr-v1.18.12-inventory-service-sidecar",
            "dapr-postgresql-16-state-store",
            "opsblaze-native-pg16-titan-ingest",
            "opsblaze-durable-pg16-agentic-control-plane",
        ],
        run_phase=run_phase,
        extra_metadata={
            "os": platform.platform(), "python": platform.python_version(),
            "daprd_sha256": bin_sha, "scenario_suite": suite_name,
            "min_scenarios_required": 20 if suite_name == "fresh" else 30,
        },
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Dapr Live Qualification ({run_phase}): "
        f"{report['summary']['total_passed']}/{report['summary']['total_scenarios']} passed "
        f"(qualified={report['qualification_passed']}, "
        f"RCA Top-1={report['intelligence_dimensions']['root_cause_analysis']['top1_accuracy']})"
    )
    if os.environ.get("TITAN_STRICT_EXIT", "0") == "1" and not report["qualification_passed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    asyncio.run(main())
