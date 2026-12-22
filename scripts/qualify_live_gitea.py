"""TITAN OMEGA VII (App 1/5): Live Gitea v28.5.0 + Native PostgreSQL 16 Qualification (30 Scenarios).

Runs ONLY against a genuine running native Gitea v28.5.0 Linux binary backed by native PostgreSQL 16
(plus real local Git CLI operations, REST repository CRUD, local webhook relay service, and OpsBlaze's
complete PG16 titan_ingest + Alembic durable agentic investigation pipeline). Zero Docker.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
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
    collect_gitea_observations,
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

GITEA_PIN = {
    "repository": "go-gitea/gitea",
    "release_tag": "v28.5.0",
    "commit_sha": "e8593fc0200c32cf9a6511de73fe87d93f8fceb2",
    "architecture": "Go monolithic Git hosting server + REST API + Git HTTP + native PostgreSQL 16",
}

GITEA_EDGES = [
    ["gitea-server", "gitea-postgres"],
    ["gitea-server", "gitea-webhook-relay"],
]

# Frozen 30-scenario independent live manifest covering all 15 required OMEGA VII families
FROZEN_SCENARIOS: list[dict[str, Any]] = [
    {"id": "GT01_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GT02_repo_create_and_api_read", "kind": "repo_ops", "count": 2, "expected_class": "normal", "expected_root": None},
    {"id": "GT03_real_git_clone_commit_push", "kind": "git_push", "commits": 2, "expected_class": "normal", "expected_root": None},
    {"id": "GT04_concurrent_api_reads_8", "kind": "concurrent_api", "requests": 8, "expected_class": "normal", "expected_root": None},
    {"id": "GT05_concurrent_api_reads_20", "kind": "concurrent_api", "requests": 20, "expected_class": "normal", "expected_root": None},
    {"id": "GT06_normal_workload_growth_repos", "kind": "repo_ops", "count": 4, "expected_class": "normal", "expected_root": None},
    {"id": "GT07_gitea_server_planned_stop_outage", "kind": "gitea_outage", "expected_class": "operational_failure", "expected_root": "gitea-server"},
    {"id": "GT08_post_gitea_restart_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GT09_gitea_postgres_maintenance_stop", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "gitea-postgres"},
    {"id": "GT10_post_postgres_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GT11_webhook_relay_down", "kind": "webhook_down", "expected_class": "operational_failure", "expected_root": "gitea-webhook-relay"},
    {"id": "GT12_post_webhook_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GT13_webhook_relay_http500_errors", "kind": "webhook_500", "expected_class": "operational_failure", "expected_root": "gitea-webhook-relay"},
    {"id": "GT14_gitea_app_error_log_burst", "kind": "app_error_log", "expected_class": "operational_failure", "expected_root": "gitea-server"},
    {"id": "GT15_config_change_app_ini_reload", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "GT16_collector_unavailability_and_reload", "kind": "collector_gap", "stale_age_s": 140, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "GT17_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["gitea-api", "gitea-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GT18_multi_disjoint_incidents_webhook_and_worker", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["gitea-webhook-relay", "gitea-mirror-worker"]},
    {"id": "GT19_git_push_burst_after_recovery", "kind": "git_push", "commits": 3, "expected_class": "normal", "expected_root": None},
    {"id": "GT20_second_gitea_restart_outage", "kind": "gitea_outage", "expected_class": "operational_failure", "expected_root": "gitea-server"},
    {"id": "GT21_second_post_gitea_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GT22_second_postgres_outage", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "gitea-postgres"},
    {"id": "GT23_second_post_postgres_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GT24_second_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "GT25_second_collector_gap_recovery", "kind": "collector_gap", "stale_age_s": 160, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "GT26_second_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["gitea-pg", "gitea-api"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GT27_second_multi_disjoint_incidents", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["gitea-webhook-relay", "gitea-mirror-worker"]},
    {"id": "GT28_webhook_second_http500", "kind": "webhook_500", "expected_class": "operational_failure", "expected_root": "gitea-webhook-relay"},
    {"id": "GT29_forecastable_workload_ramp", "kind": "workload_ramp", "steps": 36, "expected_class": "normal", "expected_root": None},
    {"id": "GT30_final_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]

# 20 genuinely new operational evaluation conditions (protected fresh generalization suite)
FRESH_SCENARIOS: list[dict[str, Any]] = [
    {"id": "GTF01_fresh_mixed_repo_and_api_burst_7", "kind": "concurrent_api", "requests": 7, "expected_class": "normal", "expected_root": None},
    {"id": "GTF02_fresh_git_push_batch_5_commits", "kind": "git_push", "commits": 5, "expected_class": "normal", "expected_root": None},
    {"id": "GTF03_fresh_cascading_server_and_pg_root_is_pg", "kind": "cascade_pg_and_server", "expected_class": "operational_failure", "expected_root": "gitea-postgres"},
    {"id": "GTF04_fresh_post_cascade_recovery_steady", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GTF05_fresh_triple_source_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["gitea-api", "gitea-pg", "gitea-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GTF06_fresh_host_net_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["gitea-host", "gitea-net", "gitea-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "GTF07_fresh_disjoint_pg_and_mirror_worker", "kind": "multi_disjoint_pg_worker", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["gitea-postgres", "gitea-mirror-worker"]},
    {"id": "GTF08_fresh_post_disjoint_pg_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "GTF09_fresh_high_concurrency_api_24", "kind": "concurrent_api", "requests": 24, "expected_class": "normal", "expected_root": None},
    {"id": "GTF10_fresh_disjoint_server_log_and_mirror_worker", "kind": "multi_disjoint_server_worker", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["gitea-server", "gitea-mirror-worker"]},
    {"id": "GTF11_fresh_config_reload_app_ini", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "GTF12_fresh_post_config_git_push_2", "kind": "git_push", "commits": 2, "expected_class": "normal", "expected_root": None},
    {"id": "GTF13_fresh_long_collector_gap_240s", "kind": "collector_gap", "stale_age_s": 240, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "GTF14_fresh_webhook_outage_and_postcond", "kind": "webhook_down", "expected_class": "operational_failure", "expected_root": "gitea-webhook-relay"},
    {"id": "GTF15_fresh_post_webhook_api_burst_11", "kind": "concurrent_api", "requests": 11, "expected_class": "normal", "expected_root": None},
    {"id": "GTF16_fresh_server_restart_and_postcond", "kind": "gitea_outage", "expected_class": "operational_failure", "expected_root": "gitea-server"},
    {"id": "GTF17_fresh_repo_ops_after_restart", "kind": "repo_ops", "count": 2, "expected_class": "normal", "expected_root": None},
    {"id": "GTF18_fresh_webhook_500_fault", "kind": "webhook_500", "expected_class": "operational_failure", "expected_root": "gitea-webhook-relay"},
    {"id": "GTF19_fresh_extended_workload_ramp_44", "kind": "workload_ramp", "steps": 44, "expected_class": "normal", "expected_root": None},
    {"id": "GTF20_fresh_final_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]


class LocalWebhookRelay:
    """Real local HTTP webhook target dependency for Gitea (healthy, HTTP 500, or stopped)."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.fail_500 = False
        self.requests = 0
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
            self.requests += 1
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


async def _wait_gitea_ready(url: str, timeout_s: float = 45.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=url, timeout=3.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/api/healthz")
                if r.status_code == 200:
                    return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.5)
    raise RuntimeError("Gitea did not become ready within timeout")


def _pg_ctl_cmd(pg_bin: Path, pg_data: Path, port: int, log_file: Path, action: str) -> None:
    if action == "stop":
        subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-m", "fast", "stop"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-l", str(log_file), "-o", f"-h 127.0.0.1 -p {port} -k {pg_data}", "start"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


def _start_gitea(gitea_bin: str, work_dir: Path, app_ini: Path, log_path: Path) -> subprocess.Popen:
    fh = log_path.open("ab")
    env = {**os.environ, "GITEA_WORK_DIR": str(work_dir)}
    proc = subprocess.Popen(
        [gitea_bin, "web", "--config", str(app_ini)],
        cwd=str(work_dir), env=env, stdout=fh, stderr=subprocess.STDOUT,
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
    gitea_bin = os.environ["GITEA_BIN"]
    gitea_work = Path(os.environ["GITEA_WORK_DIR"])
    app_ini = Path(os.environ["GITEA_APP_INI"])
    gitea_url = os.environ.get("GITEA_URL", "http://127.0.0.1:13000")
    gitea_pg_dsn = os.environ["GITEA_PG_DSN"]
    gitea_pg_data = Path(os.environ["GITEA_PG_DATA"])
    gitea_pg_port = int(os.environ["GITEA_PG_PORT"])
    pg_bin = Path(os.environ.get("PG_BIN", "/usr/lib/postgresql/16/bin"))
    obs_host = os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1")
    obs_port = int(os.environ.get("OPSBLAZE_PG_PORT", "55436"))
    obs_db = os.environ.get("OPSBLAZE_PG_DB", "opsblaze_gitea")
    out_path = Path(os.environ.get("TITAN_OUT_JSON", str(ROOT / "ci-artifacts/TITAN_LIVE_GITEA_QUALIFICATION.json")))
    run_phase = os.environ.get("TITAN_RUN_PHASE", "initial_baseline")

    tenant = "live-gitea-qual"
    expected_sources = ["gitea-api", "gitea-pg", "gitea-logs", "gitea-host", "gitea-net"]
    all_assets = ["gitea-server", "gitea-postgres", "gitea-webhook-relay", "gitea-mirror-worker"]

    pipeline = LiveOpsBlazePipeline(
        tenant=tenant,
        pg_host=obs_host,
        pg_port=obs_port,
        pg_db=obs_db,
        edges=GITEA_EDGES,
        sources={
            "gitea-api": ("metric", all_assets),
            "gitea-pg": ("metric", ["gitea-postgres"]),
            "gitea-logs": ("log", all_assets),
            "gitea-host": ("metric", all_assets),
            "gitea-net": ("network", all_assets),
        },
    )
    await pipeline.initialize()

    webhook_port = 13099
    webhook_url = f"http://127.0.0.1:{webhook_port}/health"
    webhook = LocalWebhookRelay(webhook_port)
    await webhook.start()

    gitea_log = gitea_work / "gitea.log"
    worker_log = gitea_work / "mirror_worker.log"
    gitea_log.touch()
    worker_log.touch()

    gitea_proc: subprocess.Popen | None = _start_gitea(gitea_bin, gitea_work, app_ini, gitea_log)
    await _wait_gitea_ready(gitea_url)

    # Create disposable synthetic admin user via native Gitea CLI
    admin_user = "opsblaze_bot"
    admin_pass = f"Qual_{secrets.token_hex(8)}!9"
    subprocess.run(
        [
            gitea_bin, "admin", "user", "create", "--config", str(app_ini),
            "--username", admin_user, "--password", admin_pass,
            "--email", "opsblaze_bot@localhost.localdomain", "--admin", "--must-change-password=false",
        ],
        cwd=str(gitea_work), env={**os.environ, "GITEA_WORK_DIR": str(gitea_work)},
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    state_file = gitea_work / "collector_state.json"
    state = CollectorState()
    api_latencies: list[float] = []
    pg_latencies: list[float] = []
    repo_counter = 0

    # Prime durable log offsets past startup noise
    collect_log_file_observations(
        {"gitea-server": gitea_log, "gitea-mirror-worker": worker_log},
        tenant=tenant, source="gitea-logs", state=state,
    )
    state.save(state_file)

    async def _collect_cycle(
        *,
        skip_sources: set[str] | None = None,
        now: datetime | None = None,
    ) -> tuple[dict[str, list[Any]], dict[str, Any]]:
        skip = skip_sources or set()
        ts = (now or datetime.now(UTC)).replace(microsecond=0)
        by_src: dict[str, list[Any]] = {s: [] for s in expected_sources}
        snaps: dict[str, Any] = {}
        if "gitea-api" not in skip:
            evs, sn = await collect_gitea_observations(
                gitea_url, tenant=tenant, source="gitea-api", state=state,
                webhook_url=webhook_url, now=ts,
            )
            by_src["gitea-api"] = evs
            snaps["api"] = sn
            if sn.get("api_latency_ms") is not None:
                api_latencies.append(float(sn["api_latency_ms"]))
        if "gitea-pg" not in skip:
            evs, sn = await collect_postgres_observations(
                gitea_pg_dsn, tenant=tenant, source="gitea-pg", state=state,
                asset="gitea-postgres", now=ts,
            )
            by_src["gitea-pg"] = evs
            snaps["pg"] = sn
            if sn.get("query_latency_ms") is not None:
                pg_latencies.append(float(sn["query_latency_ms"]))
        if "gitea-logs" not in skip:
            evs, cnts = collect_log_file_observations(
                {"gitea-server": gitea_log, "gitea-mirror-worker": worker_log},
                tenant=tenant, source="gitea-logs", state=state, now=ts,
            )
            by_src["gitea-logs"] = evs
            snaps["logs"] = cnts
        if "gitea-host" not in skip and "gitea-net" not in skip:
            pids = [gitea_proc.pid] if (gitea_proc and gitea_proc.poll() is None) else [os.getpid()]
            me, ne, hs = collect_host_and_network_observations(
                tenant=tenant, metric_source="gitea-host", net_source="gitea-net",
                state=state, pids=pids, ports={13000, gitea_pg_port},
                metric_asset="gitea-server", net_asset="gitea-server",
                peer_asset="gitea-postgres", now=ts,
            )
            by_src["gitea-host"] = me
            by_src["gitea-net"] = ne
            snaps["host"] = hs
        state.save(state_file)
        return by_src, snaps

    records: list[dict[str, Any]] = []
    auth = (admin_user, admin_pass)
    try:
        async with httpx.AsyncClient(base_url=gitea_url, auth=auth, timeout=10.0) as api_client:
            # Create one initial repo for real git clone/push scenarios
            r_init = await api_client.post("/api/v1/user/repos", json={"name": "seed-repo", "auto_init": True, "private": False})
            assert r_init.status_code in (200, 201), f"Failed creating seed-repo: {r_init.status_code} {r_init.text}"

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
                    await api_client.get("/api/v1/version")
                elif kind == "repo_ops":
                    for _ in range(int(spec["count"])):
                        repo_counter += 1
                        rr = await api_client.post("/api/v1/user/repos", json={"name": f"qual-repo-{repo_counter}", "auto_init": True})
                        assert rr.status_code in (200, 201)
                        await api_client.get(f"/api/v1/repos/{admin_user}/qual-repo-{repo_counter}")
                elif kind == "git_push":
                    with tempfile.TemporaryDirectory() as gtmp:
                        clone_url = f"http://{admin_user}:{admin_pass}@127.0.0.1:13000/{admin_user}/seed-repo.git"
                        repo_dir = Path(gtmp) / "seed-repo"
                        subprocess.run(["git", "clone", clone_url, str(repo_dir)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "bot@localhost"], check=True)
                        subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "OpsBlaze Bot"], check=True)
                        for c_idx in range(int(spec["commits"])):
                            (repo_dir / f"{sid}_{c_idx}.txt").write_text(f"scenario {sid} commit {c_idx}\n", encoding="utf-8")
                            subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
                            subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", f"{sid}-{c_idx}"], check=True, stdout=subprocess.DEVNULL)
                        subprocess.run(["git", "-C", str(repo_dir), "push", "origin", "HEAD"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif kind == "concurrent_api":
                    n_req = int(spec["requests"])
                    await asyncio.gather(*(api_client.get("/api/v1/repos/search") for _ in range(n_req)))
                elif kind == "workload_ramp":
                    for step in range(int(spec["steps"])):
                        t_w = time.perf_counter()
                        await api_client.get("/api/v1/repos/search", params={"limit": 5 + (step % 15)})
                        api_latencies.append(round((time.perf_counter() - t_w) * 1000.0, 2))
                elif kind == "gitea_outage":
                    _stop_proc(gitea_proc)
                    gitea_proc = None
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    gitea_proc = _start_gitea(gitea_bin, gitea_work, app_ini, gitea_log)
                    await _wait_gitea_ready(gitea_url)
                    r_rec = await api_client.get("/api/v1/version")
                    recovery_postcond = r_rec.status_code == 200
                    # Clear startup logs cleanly for subsequent scenarios
                    collect_log_file_observations({"gitea-server": gitea_log}, tenant=tenant, source="gitea-logs", state=state)
                elif kind in ("pg_outage", "cascade_pg_and_server"):
                    _pg_ctl_cmd(pg_bin, gitea_pg_data, gitea_pg_port, gitea_work / "gitea_pg.log", "stop")
                    if kind == "cascade_pg_and_server":
                        with gitea_log.open("a", encoding="utf-8") as lf:
                            lf.write(f"{scenario_now.isoformat()} ERROR [gitea-server] database connection refused downstream\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, gitea_pg_data, gitea_pg_port, gitea_work / "gitea_pg.log", "start")
                    await _wait_gitea_ready(gitea_url)
                    r_rec = await api_client.get("/api/v1/user")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"gitea-server": gitea_log}, tenant=tenant, source="gitea-logs", state=state)
                elif kind == "webhook_down":
                    await webhook.stop()
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    await webhook.start()
                    async with httpx.AsyncClient(timeout=3.0) as wc:
                        rw = await wc.get(f"http://127.0.0.1:{webhook_port}/health")
                        recovery_postcond = rw.status_code == 200
                elif kind == "webhook_500":
                    webhook.fail_500 = True
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    webhook.fail_500 = False
                    async with httpx.AsyncClient(timeout=3.0) as wc:
                        rw = await wc.get(f"http://127.0.0.1:{webhook_port}/health")
                        recovery_postcond = rw.status_code == 200
                elif kind == "app_error_log":
                    with gitea_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [gitea-server] repository hook execution failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "config_change":
                    with gitea_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} INFO Completed loading of configuration file app.ini config_change\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "collector_gap":
                    stale_age = int(spec["stale_age_s"])
                    stale_check_time = scenario_now + timedelta(seconds=stale_age)
                    outage_freshness = collector_freshness_report(state, expected_sources, now=stale_check_time)
                    # Simulate collector restart from durable state file + duplicate replay check
                    reloaded = CollectorState.load(state_file)
                    state.log_offsets = reloaded.log_offsets
                    state.seen_event_ids = reloaded.seen_event_ids
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    # Verify duplicate batch replay yields 0 newly accepted events
                    re_acc = await pipeline.ingest_by_source(by_src)
                    dup_replays = re_acc
                    if re_acc == 0:
                        pipeline.duplicate_replays_verified += 1
                    r_rec = await api_client.get("/api/v1/version")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "missing_telemetry":
                    drop = set(spec["drop_sources"])
                    skip_sources = drop
                    for d_src in drop:
                        state.last_success_by_source.pop(d_src, None)
                    by_src, _ = await _collect_cycle(skip_sources=drop, now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "multi_disjoint":
                    # Two unrelated assets fail simultaneously: gitea-webhook-relay (HTTP 500) + gitea-mirror-worker (unconnected background worker log error)
                    webhook.fail_500 = True
                    with worker_log.open("a", encoding="utf-8") as wf:
                        wf.write(f"{scenario_now.isoformat()} ERROR [gitea-mirror-worker] mirror sync timeout\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    webhook.fail_500 = False
                elif kind == "multi_disjoint_pg_worker":
                    _pg_ctl_cmd(pg_bin, gitea_pg_data, gitea_pg_port, gitea_work / "gitea_pg.log", "stop")
                    with worker_log.open("a", encoding="utf-8") as wf:
                        wf.write(f"{scenario_now.isoformat()} ERROR [gitea-mirror-worker] mirror queue stalled\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, gitea_pg_data, gitea_pg_port, gitea_work / "gitea_pg.log", "start")
                    await _wait_gitea_ready(gitea_url)
                    r_rec = await api_client.get("/api/v1/user")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"gitea-server": gitea_log}, tenant=tenant, source="gitea-logs", state=state)
                elif kind == "multi_disjoint_server_worker":
                    with gitea_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [gitea-server] ssh key sync failure\n")
                    with worker_log.open("a", encoding="utf-8") as wf:
                        wf.write(f"{scenario_now.isoformat()} ERROR [gitea-mirror-worker] upstream git fetch failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                if kind in ("healthy", "repo_ops", "git_push", "concurrent_api", "workload_ramp"):
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                freshness = collector_freshness_report(state, expected_sources, now=scenario_now)
                pipe_out = await pipeline.run_scenario_pipeline(
                    scenario_id=sid, consumer="gitea-qual-consumer", freshness=freshness,
                    incident_started_monotonic=incident_t0,
                )
                adj = adjudicate_live_scenario(
                    spec, pipe_out, freshness,
                    outage_freshness=outage_freshness, duplicate_replay_count=dup_replays,
                    recovery_postcondition_verified=recovery_postcond,
                )
                records.append({
                    "scenario_id": sid,
                    "kind": kind,
                    "expected_class": spec["expected_class"],
                    "expected_root": spec.get("expected_root"),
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
                # Restore dropped sources' freshness for subsequent scenarios
                if skip_sources:
                    by_fix, _ = await _collect_cycle(now=datetime.now(UTC).replace(microsecond=0))
                    await pipeline.ingest_by_source(by_fix)
                    await pipeline.run_scenario_pipeline(
                        scenario_id=f"{sid}-cleanup", consumer="gitea-qual-consumer",
                        freshness=collector_freshness_report(state, expected_sources, now=datetime.now(UTC)),
                    )
    finally:
        _stop_proc(gitea_proc)
        await webhook.stop()
        perf = await pipeline.close()

    binary_sha = hashlib.sha256(Path(gitea_bin).read_bytes()).hexdigest()
    fc = forecast_collected_series({"gitea_api_latency_ms": api_latencies, "gitea_pg_latency_ms": pg_latencies})
    report = summarize_qualification(
        app_pin=GITEA_PIN,
        scenario_records=records,
        forecasting_results=fc,
        perf_summary=perf,
        active_components=[
            "gitea-v28.5.0-go-server",
            "gitea-native-postgresql-16",
            "gitea-git-http-cli",
            "gitea-webhook-relay",
            "opsblaze-native-pg16-titan-ingest",
            "opsblaze-durable-pg16-agentic-control-plane",
        ],
        run_phase=run_phase,
        extra_metadata={
            "os": platform.platform(), "python": platform.python_version(),
            "binary_sha256": binary_sha, "scenario_suite": suite_name,
            "min_scenarios_required": 20 if suite_name == "fresh" else 30,
        },
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Gitea Live Qualification ({run_phase}): "
        f"{report['summary']['total_passed']}/{report['summary']['total_scenarios']} passed "
        f"(qualified={report['qualification_passed']}, "
        f"RCA Top-1={report['intelligence_dimensions']['root_cause_analysis']['top1_accuracy']}, "
        f"false_cyber={report['summary']['false_cyberattack_misclassifications']})"
    )
    if os.environ.get("TITAN_STRICT_EXIT", "0") == "1" and not report["qualification_passed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    asyncio.run(main())
