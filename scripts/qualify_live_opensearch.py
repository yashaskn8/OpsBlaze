"""TITAN OMEGA VII (App 4/5): Live OpenSearch 2.19.9 + Native PG16 Qualification (30 Scenarios).

Runs ONLY against a genuine running native OpenSearch 2.19.9 Linux tarball distribution
(resource-bounded JVM heap -Xms512m -Xmx512m, single-node loopback, real Lucene indexing/search,
cluster health & JVM/storage node stats) plus OpsBlaze's complete PG16 titan_ingest + Alembic
durable agentic investigation pipeline. Zero Docker.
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
    collect_host_and_network_observations,
    collect_log_file_observations,
    collect_opensearch_observations,
    collector_freshness_report,
)
from backend.security_ingest import SecurityEventV2  # noqa: E402
from scripts.titan_live_common import (  # noqa: E402
    LiveOpsBlazePipeline,
    adjudicate_live_scenario,
    forecast_collected_series,
    summarize_qualification,
)

OPENSEARCH_PIN = {
    "repository": "opensearch-project/OpenSearch",
    "release_tag": "2.19.9",
    "commit_sha": "9a5fbcd2e9bfce2635630274d560ed49eb369e8e",
    "architecture": "Java/Lucene distributed search & analytics engine (cluster health, indexing, search, JVM heap, storage)",
}

OPENSEARCH_EDGES = [
    ["opensearch-node", "opensearch-storage"],
    ["opensearch-node", "opensearch-ingest-relay"],
]

FROZEN_SCENARIOS: list[dict[str, Any]] = [
    {"id": "OS01_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OS02_index_synthetic_documents", "kind": "index_docs", "count": 20, "expected_class": "normal", "expected_root": None},
    {"id": "OS03_full_text_search_queries", "kind": "search_burst", "requests": 8, "expected_class": "normal", "expected_root": None},
    {"id": "OS04_concurrent_search_burst_20", "kind": "search_burst", "requests": 20, "expected_class": "normal", "expected_root": None},
    {"id": "OS05_normal_index_growth_40_docs", "kind": "index_docs", "count": 40, "expected_class": "normal", "expected_root": None},
    {"id": "OS06_opensearch_node_planned_restart", "kind": "os_outage", "expected_class": "operational_failure", "expected_root": "opensearch-node"},
    {"id": "OS07_post_node_restart_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OS08_ingest_relay_down", "kind": "relay_down", "expected_class": "operational_failure", "expected_root": "opensearch-ingest-relay"},
    {"id": "OS09_post_relay_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OS10_ingest_relay_http500", "kind": "relay_500", "expected_class": "operational_failure", "expected_root": "opensearch-ingest-relay"},
    {"id": "OS11_opensearch_app_error_log", "kind": "app_error_log", "expected_class": "operational_failure", "expected_root": "opensearch-node"},
    {"id": "OS12_cluster_settings_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "OS13_collector_unavailability_and_reload", "kind": "collector_gap", "stale_age_s": 145, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "OS14_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["os-api", "os-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "OS15_multi_disjoint_relay_and_snapshot_worker", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["opensearch-ingest-relay", "opensearch-snapshot-worker"]},
    {"id": "OS16_storage_pressure_log_error", "kind": "storage_error", "expected_class": "operational_failure", "expected_root": "opensearch-storage"},
    {"id": "OS17_post_storage_check_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OS18_concurrent_search_burst_15", "kind": "search_burst", "requests": 15, "expected_class": "normal", "expected_root": None},
    {"id": "OS19_second_node_restart_outage", "kind": "os_outage", "expected_class": "operational_failure", "expected_root": "opensearch-node"},
    {"id": "OS20_second_post_node_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OS21_second_ingest_relay_down", "kind": "relay_down", "expected_class": "operational_failure", "expected_root": "opensearch-ingest-relay"},
    {"id": "OS22_second_post_relay_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OS23_second_cluster_settings_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "OS24_second_collector_gap_recovery", "kind": "collector_gap", "stale_age_s": 160, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "OS25_second_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["os-api", "os-host"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "OS26_second_multi_disjoint_incidents", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["opensearch-ingest-relay", "opensearch-snapshot-worker"]},
    {"id": "OS27_second_storage_error", "kind": "storage_error", "expected_class": "operational_failure", "expected_root": "opensearch-storage"},
    {"id": "OS28_second_ingest_relay_http500", "kind": "relay_500", "expected_class": "operational_failure", "expected_root": "opensearch-ingest-relay"},
    {"id": "OS29_forecastable_search_workload_ramp", "kind": "workload_ramp", "steps": 36, "expected_class": "normal", "expected_root": None},
    {"id": "OS30_final_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]

FRESH_SCENARIOS: list[dict[str, Any]] = [
    {"id": "OSF01_fresh_index_batch_12_docs", "kind": "index_docs", "count": 12, "expected_class": "normal", "expected_root": None},
    {"id": "OSF02_fresh_search_burst_11", "kind": "search_burst", "requests": 11, "expected_class": "normal", "expected_root": None},
    {"id": "OSF03_fresh_cascading_node_and_storage_root_is_storage", "kind": "cascade_storage_and_node", "expected_class": "operational_failure", "expected_root": "opensearch-storage"},
    {"id": "OSF04_fresh_post_cascade_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OSF05_fresh_triple_source_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["os-api", "os-logs", "os-host"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "OSF06_fresh_host_net_logs_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["os-host", "os-net", "os-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "OSF07_fresh_disjoint_storage_and_snapshot_worker", "kind": "multi_disjoint_storage_snap", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["opensearch-storage", "opensearch-snapshot-worker"]},
    {"id": "OSF08_fresh_post_disjoint_storage_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "OSF09_fresh_high_concurrency_search_28", "kind": "search_burst", "requests": 28, "expected_class": "normal", "expected_root": None},
    {"id": "OSF10_fresh_disjoint_node_and_snapshot_worker", "kind": "multi_disjoint_node_snap", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["opensearch-node", "opensearch-snapshot-worker"]},
    {"id": "OSF11_fresh_cluster_settings_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "OSF12_fresh_post_config_index_15_docs", "kind": "index_docs", "count": 15, "expected_class": "normal", "expected_root": None},
    {"id": "OSF13_fresh_long_collector_gap_240s", "kind": "collector_gap", "stale_age_s": 240, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "OSF14_fresh_relay_down_and_postcond", "kind": "relay_down", "expected_class": "operational_failure", "expected_root": "opensearch-ingest-relay"},
    {"id": "OSF15_fresh_post_relay_search_burst_9", "kind": "search_burst", "requests": 9, "expected_class": "normal", "expected_root": None},
    {"id": "OSF16_fresh_node_restart_and_postcond", "kind": "os_outage", "expected_class": "operational_failure", "expected_root": "opensearch-node"},
    {"id": "OSF17_fresh_index_after_restart_10_docs", "kind": "index_docs", "count": 10, "expected_class": "normal", "expected_root": None},
    {"id": "OSF18_fresh_relay_http500_fault", "kind": "relay_500", "expected_class": "operational_failure", "expected_root": "opensearch-ingest-relay"},
    {"id": "OSF19_fresh_extended_search_ramp_44", "kind": "workload_ramp", "steps": 44, "expected_class": "normal", "expected_root": None},
    {"id": "OSF20_fresh_final_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]


class LocalIngestRelay:
    """Real local HTTP ingest relay dependency feeding OpenSearch."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.fail_500 = False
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
            if self.fail_500:
                body = b'{"status":"error"}\n'
                resp = b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n" + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            else:
                body = b'{"status":"ok"}\n'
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


async def _wait_opensearch_ready(url: str, timeout_s: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=url, timeout=4.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/_cluster/health")
                if r.status_code == 200 and (r.json() or {}).get("status") in ("green", "yellow"):
                    return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(1.0)
    raise RuntimeError("OpenSearch did not become ready within timeout")


def _start_opensearch(os_home: Path, log_path: Path) -> subprocess.Popen:
    fh = log_path.open("ab")
    env = {**os.environ, "OPENSEARCH_JAVA_OPTS": "-Xms512m -Xmx512m"}
    proc = subprocess.Popen(
        [str(os_home / "bin/opensearch")],
        cwd=str(os_home), env=env, stdout=fh, stderr=subprocess.STDOUT,
    )
    proc._log_fh = fh  # type: ignore[attr-defined]
    return proc


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    fh = getattr(proc, "_log_fh", None)
    if fh is not None:
        fh.close()


async def main() -> None:
    os_home = Path(os.environ["OPENSEARCH_HOME"])
    os_work = Path(os.environ["OPENSEARCH_WORK_DIR"])
    os_url = os.environ.get("OPENSEARCH_URL", "http://127.0.0.1:19200")
    obs_host = os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1")
    obs_port = int(os.environ.get("OPSBLAZE_PG_PORT", "55442"))
    obs_db = os.environ.get("OPSBLAZE_PG_DB", "opsblaze_os")
    out_path = Path(os.environ.get("TITAN_OUT_JSON", str(ROOT / "ci-artifacts/TITAN_LIVE_OPENSEARCH_QUALIFICATION.json")))
    run_phase = os.environ.get("TITAN_RUN_PHASE", "initial_baseline")

    tenant = "live-opensearch-qual"
    expected_sources = ["os-api", "os-logs", "os-host", "os-net"]
    all_assets = ["opensearch-node", "opensearch-storage", "opensearch-ingest-relay", "opensearch-snapshot-worker"]

    pipeline = LiveOpsBlazePipeline(
        tenant=tenant, pg_host=obs_host, pg_port=obs_port, pg_db=obs_db,
        edges=OPENSEARCH_EDGES,
        sources={
            "os-api": ("metric", all_assets),
            "os-logs": ("log", all_assets),
            "os-host": ("metric", all_assets),
            "os-net": ("network", all_assets),
        },
    )
    await pipeline.initialize()

    relay_port = 19299
    relay_url = f"http://127.0.0.1:{relay_port}/health"
    relay = LocalIngestRelay(relay_port)
    await relay.start()

    os_log = os_work / "opensearch.log"
    snap_log = os_work / "snapshot_worker.log"
    stor_log = os_work / "storage.log"
    for p in (os_log, snap_log, stor_log):
        p.touch()

    os_proc: subprocess.Popen | None = _start_opensearch(os_home, os_log)
    await _wait_opensearch_ready(os_url)

    state_file = os_work / "collector_state.json"
    state = CollectorState()
    api_latencies: list[float] = []
    heap_series: list[float] = []
    doc_counter = 0

    collect_log_file_observations(
        {"opensearch-node": os_log, "opensearch-snapshot-worker": snap_log, "opensearch-storage": stor_log},
        tenant=tenant, source="os-logs", state=state,
    )
    state.save(state_file)

    async def _probe_relay(ts: datetime) -> list[SecurityEventV2]:
        evs: list[SecurityEventV2] = []
        pseq = state.next_poll_seq()
        async with httpx.AsyncClient(timeout=2.5) as rc:
            t0 = time.perf_counter()
            try:
                rr = await rc.get(relay_url)
                ms = (time.perf_counter() - t0) * 1000.0
                ok = rr.status_code == 200
                ev_id = f"os-rel-{pseq}-{int(ts.timestamp())}-{rr.status_code}"
                if state.remember(ev_id):
                    evs.append(SecurityEventV2(
                        version=2, tenant=tenant, source="os-api", event_id=ev_id,
                        asset="opensearch-ingest-relay", kind="metric", observed=ts,
                        action="recovery" if ok else "degradation",
                        outcome="success" if ok else "failure",
                        latency_ms=round(ms, 2), error_rate=0.0 if ok else 1.0,
                    ))
            except Exception:  # noqa: BLE001
                ms = (time.perf_counter() - t0) * 1000.0
                ev_id = f"os-rel-down-{pseq}-{int(ts.timestamp())}"
                if state.remember(ev_id):
                    evs.append(SecurityEventV2(
                        version=2, tenant=tenant, source="os-api", event_id=ev_id,
                        asset="opensearch-ingest-relay", kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(ms, 2), error_rate=1.0,
                    ))
        return evs

    async def _collect_cycle(*, skip_sources: set[str] | None = None, now: datetime | None = None) -> tuple[dict[str, list[Any]], dict[str, Any]]:
        skip = skip_sources or set()
        ts = (now or datetime.now(UTC)).replace(microsecond=0)
        by_src: dict[str, list[Any]] = {s: [] for s in expected_sources}
        snaps: dict[str, Any] = {}
        if "os-api" not in skip:
            evs, sn = await collect_opensearch_observations(
                os_url, tenant=tenant, source="os-api", state=state, now=ts,
            )
            evs.extend(await _probe_relay(ts))
            by_src["os-api"] = evs
            snaps["api"] = sn
            if sn.get("api_latency_ms") is not None:
                api_latencies.append(float(sn["api_latency_ms"]))
            if sn.get("jvm_heap_pct") is not None:
                heap_series.append(float(sn["jvm_heap_pct"]))
        if "os-logs" not in skip:
            evs, cnts = collect_log_file_observations(
                {"opensearch-node": os_log, "opensearch-snapshot-worker": snap_log, "opensearch-storage": stor_log},
                tenant=tenant, source="os-logs", state=state, now=ts,
            )
            by_src["os-logs"] = evs
            snaps["logs"] = cnts
        if "os-host" not in skip and "os-net" not in skip:
            pids = [os_proc.pid] if (os_proc and os_proc.poll() is None) else [os.getpid()]
            me, ne, hs = collect_host_and_network_observations(
                tenant=tenant, metric_source="os-host", net_source="os-net",
                state=state, pids=pids, ports={19200, relay_port},
                metric_asset="opensearch-node", net_asset="opensearch-node",
                peer_asset="opensearch-ingest-relay", now=ts,
            )
            by_src["os-host"] = me
            by_src["os-net"] = ne
            snaps["host"] = hs
        state.save(state_file)
        return by_src, snaps

    records: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(base_url=os_url, timeout=10.0) as client:
            # Create single-shard 0-replica disposable index so single-node cluster stays green!
            await client.put("/qual-docs", json={"settings": {"number_of_shards": 1, "number_of_replicas": 0}})

            suite_name = os.environ.get("TITAN_SCENARIO_SUITE", "regression")
            active_scenarios = FRESH_SCENARIOS if suite_name == "fresh" else FROZEN_SCENARIOS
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
                    await client.get("/_cluster/health")
                elif kind == "index_docs":
                    lines = []
                    for _ in range(int(spec["count"])):
                        doc_counter += 1
                        lines.append(json.dumps({"index": {"_index": "qual-docs", "_id": f"d-{doc_counter}"}}))
                        lines.append(json.dumps({"title": f"synthetic doc {doc_counter}", "category": "telemetry", "val": doc_counter % 50}))
                    rb = await client.post("/_bulk?refresh=true", content="\n".join(lines) + "\n", headers={"Content-Type": "application/x-ndjson"})
                    assert rb.status_code == 200
                elif kind == "search_burst":
                    n_req = int(spec["requests"])
                    await asyncio.gather(*(client.get("/qual-docs/_search", params={"q": "telemetry"}) for _ in range(n_req)))
                elif kind == "workload_ramp":
                    for _ in range(int(spec["steps"])):
                        tw = time.perf_counter()
                        await client.get("/qual-docs/_search", params={"q": "synthetic"})
                        api_latencies.append(round((time.perf_counter() - tw) * 1000.0, 2))
                elif kind == "os_outage":
                    _stop_proc(os_proc)
                    os_proc = None
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    os_proc = _start_opensearch(os_home, os_log)
                    await _wait_opensearch_ready(os_url)
                    r_rec = await client.get("/_cluster/health")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"opensearch-node": os_log}, tenant=tenant, source="os-logs", state=state)
                elif kind == "relay_down":
                    await relay.stop()
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    await relay.start()
                    async with httpx.AsyncClient(timeout=3.0) as rc_cli:
                        rr = await rc_cli.get(f"http://127.0.0.1:{relay_port}/health")
                        recovery_postcond = rr.status_code == 200
                elif kind == "relay_500":
                    relay.fail_500 = True
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    relay.fail_500 = False
                    async with httpx.AsyncClient(timeout=3.0) as rc_cli:
                        rr = await rc_cli.get(f"http://127.0.0.1:{relay_port}/health")
                        recovery_postcond = rr.status_code == 200
                elif kind == "app_error_log":
                    with os_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [opensearch-node] search thread pool rejected execution\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind in ("storage_error", "cascade_storage_and_node"):
                    with stor_log.open("a", encoding="utf-8") as sf:
                        sf.write(f"{scenario_now.isoformat()} ERROR [opensearch-storage] lucene segment fsync I/O timeout\n")
                    if kind == "cascade_storage_and_node":
                        with os_log.open("a", encoding="utf-8") as lf:
                            lf.write(f"{scenario_now.isoformat()} ERROR [opensearch-node] shard write failed due to storage I/O error\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "config_change":
                    await client.put("/_cluster/settings", json={"transient": {"indices.recovery.max_bytes_per_sec": "40mb"}})
                    with os_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} INFO Completed loading of configuration file cluster settings config_change\n")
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
                    r_rec = await client.get("/_cluster/health")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "missing_telemetry":
                    drop = set(spec["drop_sources"])
                    skip_sources = drop
                    for d_src in drop:
                        state.last_success_by_source.pop(d_src, None)
                    by_src, _ = await _collect_cycle(skip_sources=drop, now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "multi_disjoint":
                    relay.fail_500 = True
                    with snap_log.open("a", encoding="utf-8") as sf:
                        sf.write(f"{scenario_now.isoformat()} ERROR [opensearch-snapshot-worker] repository snapshot upload failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    relay.fail_500 = False
                elif kind == "multi_disjoint_storage_snap":
                    with stor_log.open("a", encoding="utf-8") as stf:
                        stf.write(f"{scenario_now.isoformat()} ERROR [opensearch-storage] translog disk flush failed\n")
                    with snap_log.open("a", encoding="utf-8") as sf:
                        sf.write(f"{scenario_now.isoformat()} ERROR [opensearch-snapshot-worker] snapshot manifest checksum error\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "multi_disjoint_node_snap":
                    with os_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [opensearch-node] circuit breaker data limit exceeded\n")
                    with snap_log.open("a", encoding="utf-8") as sf:
                        sf.write(f"{scenario_now.isoformat()} ERROR [opensearch-snapshot-worker] snapshot repository timeout\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                if kind in ("healthy", "index_docs", "search_burst", "workload_ramp"):
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                freshness = collector_freshness_report(state, expected_sources, now=scenario_now)
                pipe_out = await pipeline.run_scenario_pipeline(
                    scenario_id=sid, consumer="os-qual-consumer", freshness=freshness,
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
                        scenario_id=f"{sid}-cleanup", consumer="os-qual-consumer",
                        freshness=collector_freshness_report(state, expected_sources, now=datetime.now(UTC)),
                    )
    finally:
        _stop_proc(os_proc)
        await relay.stop()
        perf = await pipeline.close()

    bin_sha = hashlib.sha256((os_home / "bin/opensearch").read_bytes()).hexdigest()
    fc = forecast_collected_series({"opensearch_api_latency_ms": api_latencies, "opensearch_jvm_heap_pct": heap_series})
    report = summarize_qualification(
        app_pin=OPENSEARCH_PIN, scenario_records=records, forecasting_results=fc, perf_summary=perf,
        active_components=[
            "opensearch-2.19.9-lucene-node",
            "opensearch-storage-fs",
            "opensearch-ingest-relay",
            "opsblaze-native-pg16-titan-ingest",
            "opsblaze-durable-pg16-agentic-control-plane",
        ],
        run_phase=run_phase,
        extra_metadata={
            "os": platform.platform(), "python": platform.python_version(),
            "launcher_sha256": bin_sha, "scenario_suite": suite_name,
            "min_scenarios_required": 20 if suite_name == "fresh" else 30,
        },
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"OpenSearch Live Qualification ({run_phase}): "
        f"{report['summary']['total_passed']}/{report['summary']['total_scenarios']} passed "
        f"(qualified={report['qualification_passed']}, "
        f"RCA Top-1={report['intelligence_dimensions']['root_cause_analysis']['top1_accuracy']})"
    )
    if os.environ.get("TITAN_STRICT_EXIT", "0") == "1" and not report["qualification_passed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    asyncio.run(main())
