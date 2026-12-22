"""TITAN OMEGA VII (App 3/5): Live Keycloak 26.8.4 + OpenJDK 21 + Native PG16 Qualification (30 Scenarios).

Runs ONLY against a genuine running native Keycloak 26.8.4 distribution on OpenJDK 21 backed by
native PostgreSQL 16 with synthetic disposable realm/users (no real accounts), live OIDC discovery,
live JWKS verification, real OAuth2 token issuance, and OpsBlaze's complete PG16 titan_ingest +
Alembic durable agentic investigation pipeline. Keeps Enterprise G1 strictly BLOCKED. Zero Docker.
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
    collect_keycloak_observations,
    collect_log_file_observations,
    collect_postgres_observations,
    collector_freshness_report,
)
from backend.security_ingest import SecurityEventV2  # noqa: E402
from scripts.titan_live_common import (  # noqa: E402
    LiveOpsBlazePipeline,
    adjudicate_live_scenario,
    forecast_collected_series,
    summarize_qualification,
)

KEYCLOAK_PIN = {
    "repository": "keycloak/keycloak",
    "release_tag": "26.8.4",
    "commit_sha": "25276dfef2cd63ca74882346ba44a4d90cf31488",
    "architecture": "Java/Quarkus Identity & Access Management (OIDC/OAuth2/JWKS/Admin API) + OpenJDK 21 + native PostgreSQL 16",
}

KEYCLOAK_EDGES = [
    ["keycloak-server", "keycloak-postgres"],
    ["keycloak-server", "keycloak-federation-proxy"],
]

FROZEN_SCENARIOS: list[dict[str, Any]] = [
    {"id": "KC01_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KC02_oidc_discovery_and_jwks_check", "kind": "oidc_check", "expected_class": "normal", "expected_root": None},
    {"id": "KC03_synthetic_client_token_issuance", "kind": "token_issue", "count": 4, "expected_class": "normal", "expected_root": None},
    {"id": "KC04_concurrent_oidc_discovery_10", "kind": "concurrent_oidc", "requests": 10, "expected_class": "normal", "expected_root": None},
    {"id": "KC05_concurrent_token_issuance_12", "kind": "token_issue", "count": 12, "expected_class": "normal", "expected_root": None},
    {"id": "KC06_keycloak_server_planned_restart", "kind": "kc_outage", "expected_class": "operational_failure", "expected_root": "keycloak-server"},
    {"id": "KC07_post_keycloak_restart_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KC08_keycloak_postgres_maintenance_stop", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "keycloak-postgres"},
    {"id": "KC09_post_postgres_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KC10_federation_proxy_down", "kind": "fed_down", "expected_class": "operational_failure", "expected_root": "keycloak-federation-proxy"},
    {"id": "KC11_post_federation_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KC12_federation_proxy_http500", "kind": "fed_500", "expected_class": "operational_failure", "expected_root": "keycloak-federation-proxy"},
    {"id": "KC13_keycloak_app_error_log", "kind": "app_error_log", "expected_class": "operational_failure", "expected_root": "keycloak-server"},
    {"id": "KC14_realm_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "KC15_collector_unavailability_and_reload", "kind": "collector_gap", "stale_age_s": 145, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "KC16_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["kc-api", "kc-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "KC17_multi_disjoint_fed_and_audit_exporter", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["keycloak-federation-proxy", "keycloak-audit-exporter"]},
    {"id": "KC18_normal_token_workload_growth", "kind": "token_issue", "count": 8, "expected_class": "normal", "expected_root": None},
    {"id": "KC19_second_keycloak_restart_outage", "kind": "kc_outage", "expected_class": "operational_failure", "expected_root": "keycloak-server"},
    {"id": "KC20_second_post_keycloak_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KC21_second_postgres_outage", "kind": "pg_outage", "expected_class": "operational_failure", "expected_root": "keycloak-postgres"},
    {"id": "KC22_second_post_postgres_recovery", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KC23_second_federation_http500", "kind": "fed_500", "expected_class": "operational_failure", "expected_root": "keycloak-federation-proxy"},
    {"id": "KC24_second_realm_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "KC25_second_collector_gap_recovery", "kind": "collector_gap", "stale_age_s": 160, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "KC26_second_missing_telemetry_abstention", "kind": "missing_telemetry", "drop_sources": ["kc-pg", "kc-api"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "KC27_second_multi_disjoint_incidents", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["keycloak-federation-proxy", "keycloak-audit-exporter"]},
    {"id": "KC28_concurrent_oidc_discovery_18", "kind": "concurrent_oidc", "requests": 18, "expected_class": "normal", "expected_root": None},
    {"id": "KC29_forecastable_oidc_workload_ramp", "kind": "workload_ramp", "steps": 36, "expected_class": "normal", "expected_root": None},
    {"id": "KC30_final_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]

FRESH_SCENARIOS: list[dict[str, Any]] = [
    {"id": "KCF01_fresh_oidc_burst_7", "kind": "concurrent_oidc", "requests": 7, "expected_class": "normal", "expected_root": None},
    {"id": "KCF02_fresh_token_issue_batch_6", "kind": "token_issue", "count": 6, "expected_class": "normal", "expected_root": None},
    {"id": "KCF03_fresh_cascading_kc_and_pg_root_is_pg", "kind": "cascade_pg_and_server", "expected_class": "operational_failure", "expected_root": "keycloak-postgres"},
    {"id": "KCF04_fresh_post_cascade_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KCF05_fresh_triple_source_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["kc-api", "kc-pg", "kc-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "KCF06_fresh_host_net_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["kc-host", "kc-net", "kc-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "KCF07_fresh_disjoint_pg_and_audit_exporter", "kind": "multi_disjoint_pg_audit", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["keycloak-postgres", "keycloak-audit-exporter"]},
    {"id": "KCF08_fresh_post_disjoint_pg_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "KCF09_fresh_high_concurrency_oidc_24", "kind": "concurrent_oidc", "requests": 24, "expected_class": "normal", "expected_root": None},
    {"id": "KCF10_fresh_disjoint_server_log_and_audit_exporter", "kind": "multi_disjoint_server_audit", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["keycloak-server", "keycloak-audit-exporter"]},
    {"id": "KCF11_fresh_realm_config_change", "kind": "config_change", "expected_class": "config_change", "expected_root": None},
    {"id": "KCF12_fresh_post_config_token_issue_5", "kind": "token_issue", "count": 5, "expected_class": "normal", "expected_root": None},
    {"id": "KCF13_fresh_long_collector_gap_240s", "kind": "collector_gap", "stale_age_s": 240, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "KCF14_fresh_federation_down_and_postcond", "kind": "fed_down", "expected_class": "operational_failure", "expected_root": "keycloak-federation-proxy"},
    {"id": "KCF15_fresh_post_fed_oidc_check", "kind": "oidc_check", "expected_class": "normal", "expected_root": None},
    {"id": "KCF16_fresh_server_restart_and_postcond", "kind": "kc_outage", "expected_class": "operational_failure", "expected_root": "keycloak-server"},
    {"id": "KCF17_fresh_token_issue_after_restart_4", "kind": "token_issue", "count": 4, "expected_class": "normal", "expected_root": None},
    {"id": "KCF18_fresh_federation_500_fault", "kind": "fed_500", "expected_class": "operational_failure", "expected_root": "keycloak-federation-proxy"},
    {"id": "KCF19_fresh_extended_oidc_ramp_44", "kind": "workload_ramp", "steps": 44, "expected_class": "normal", "expected_root": None},
    {"id": "KCF20_fresh_final_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]


class LocalFederationProxy:
    """Real local HTTP upstream directory/federation dependency for Keycloak."""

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


async def _wait_kc_ready(mgmt_url: str, base_url: str, timeout_s: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(timeout=4.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get(f"{mgmt_url}/health/ready")
                if r.status_code == 200:
                    ro = await client.get(f"{base_url}/realms/master/.well-known/openid-configuration")
                    if ro.status_code == 200:
                        return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(1.0)
    raise RuntimeError("Keycloak did not become ready within timeout")


def _pg_ctl_cmd(pg_bin: Path, pg_data: Path, port: int, log_file: Path, action: str) -> None:
    if action == "stop":
        subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-m", "fast", "stop"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", str(pg_data), "-l", str(log_file), "-o", f"-h 127.0.0.1 -p {port} -k {pg_data}", "start"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


def _start_keycloak(kc_home: Path, pg_port: int, admin_pass: str, log_path: Path) -> subprocess.Popen:
    fh = log_path.open("ab")
    env = {
        **os.environ,
        "KC_BOOTSTRAP_ADMIN_USERNAME": "admin",
        "KC_BOOTSTRAP_ADMIN_PASSWORD": admin_pass,
        "JAVA_OPTS_APPEND": "-Xms256m -Xmx512m",
    }
    proc = subprocess.Popen(
        [
            str(kc_home / "bin/kc.sh"), "start-dev",
            "--db=postgres",
            f"--db-url=jdbc:postgresql://127.0.0.1:{pg_port}/kc_meta",
            "--db-username=lab",
            "--db-password=lab",
            "--http-host=127.0.0.1",
            "--http-port=18080",
            "--http-management-port=19000",
            "--health-enabled=true",
            "--metrics-enabled=true",
        ],
        cwd=str(kc_home), env=env, stdout=fh, stderr=subprocess.STDOUT,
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
    kc_home = Path(os.environ["KEYCLOAK_HOME"])
    kc_work = Path(os.environ["KEYCLOAK_WORK_DIR"])
    kc_url = os.environ.get("KEYCLOAK_URL", "http://127.0.0.1:18080")
    kc_mgmt = os.environ.get("KEYCLOAK_MGMT_URL", "http://127.0.0.1:19000")
    kc_admin_pass = os.environ["KEYCLOAK_ADMIN_PASSWORD"]
    kc_pg_dsn = os.environ["KEYCLOAK_PG_DSN"]
    kc_pg_data = Path(os.environ["KEYCLOAK_PG_DATA"])
    kc_pg_port = int(os.environ["KEYCLOAK_PG_PORT"])
    pg_bin = Path(os.environ.get("PG_BIN", "/usr/lib/postgresql/16/bin"))
    obs_host = os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1")
    obs_port = int(os.environ.get("OPSBLAZE_PG_PORT", "55440"))
    obs_db = os.environ.get("OPSBLAZE_PG_DB", "opsblaze_kc")
    out_path = Path(os.environ.get("TITAN_OUT_JSON", str(ROOT / "ci-artifacts/TITAN_LIVE_KEYCLOAK_QUALIFICATION.json")))
    run_phase = os.environ.get("TITAN_RUN_PHASE", "initial_baseline")

    tenant = "live-keycloak-qual"
    expected_sources = ["kc-api", "kc-pg", "kc-logs", "kc-host", "kc-net"]
    all_assets = ["keycloak-server", "keycloak-postgres", "keycloak-federation-proxy", "keycloak-audit-exporter"]

    pipeline = LiveOpsBlazePipeline(
        tenant=tenant, pg_host=obs_host, pg_port=obs_port, pg_db=obs_db,
        edges=KEYCLOAK_EDGES,
        sources={
            "kc-api": ("metric", all_assets),
            "kc-pg": ("metric", ["keycloak-postgres"]),
            "kc-logs": ("log", all_assets),
            "kc-host": ("metric", all_assets),
            "kc-net": ("network", all_assets),
        },
    )
    await pipeline.initialize()

    fed_port = 18099
    fed_url = f"http://127.0.0.1:{fed_port}/health"
    fed_proxy = LocalFederationProxy(fed_port)
    await fed_proxy.start()

    kc_log = kc_work / "keycloak.log"
    audit_log = kc_work / "audit_exporter.log"
    kc_log.touch()
    audit_log.touch()

    kc_proc: subprocess.Popen | None = _start_keycloak(kc_home, kc_pg_port, kc_admin_pass, kc_log)
    await _wait_kc_ready(kc_mgmt, kc_url)

    state_file = kc_work / "collector_state.json"
    state = CollectorState()
    oidc_latencies: list[float] = []
    pg_latencies: list[float] = []
    oidc_staging_check: dict[str, Any] = {"enterprise_g1_status": "BLOCKED"}

    collect_log_file_observations(
        {"keycloak-server": kc_log, "keycloak-audit-exporter": audit_log},
        tenant=tenant, source="kc-logs", state=state,
    )
    state.save(state_file)

    async def _probe_federation(ts: datetime) -> list[SecurityEventV2]:
        evs: list[SecurityEventV2] = []
        pseq = state.next_poll_seq()
        async with httpx.AsyncClient(timeout=2.5) as fc:
            t0 = time.perf_counter()
            try:
                rf = await fc.get(fed_url)
                ms = (time.perf_counter() - t0) * 1000.0
                ok = rf.status_code == 200
                ev_id = f"kc-fed-{pseq}-{int(ts.timestamp())}-{rf.status_code}"
                if state.remember(ev_id):
                    evs.append(SecurityEventV2(
                        version=2, tenant=tenant, source="kc-api", event_id=ev_id,
                        asset="keycloak-federation-proxy", kind="metric", observed=ts,
                        action="recovery" if ok else "degradation",
                        outcome="success" if ok else "failure",
                        latency_ms=round(ms, 2), error_rate=0.0 if ok else 1.0,
                    ))
            except Exception:  # noqa: BLE001
                ms = (time.perf_counter() - t0) * 1000.0
                ev_id = f"kc-fed-down-{pseq}-{int(ts.timestamp())}"
                if state.remember(ev_id):
                    evs.append(SecurityEventV2(
                        version=2, tenant=tenant, source="kc-api", event_id=ev_id,
                        asset="keycloak-federation-proxy", kind="metric", observed=ts,
                        action="degradation", outcome="failure",
                        latency_ms=round(ms, 2), error_rate=1.0,
                    ))
        return evs

    async def _collect_cycle(*, skip_sources: set[str] | None = None, now: datetime | None = None) -> tuple[dict[str, list[Any]], dict[str, Any]]:
        skip = skip_sources or set()
        ts = (now or datetime.now(UTC)).replace(microsecond=0)
        by_src: dict[str, list[Any]] = {s: [] for s in expected_sources}
        snaps: dict[str, Any] = {}
        if "kc-api" not in skip:
            evs, sn = await collect_keycloak_observations(
                kc_url, kc_mgmt, realm="master", tenant=tenant, source="kc-api", state=state, now=ts,
            )
            evs.extend(await _probe_federation(ts))
            by_src["kc-api"] = evs
            snaps["api"] = sn
            if sn.get("oidc_latency_ms") is not None:
                oidc_latencies.append(float(sn["oidc_latency_ms"]))
        if "kc-pg" not in skip:
            evs, sn = await collect_postgres_observations(
                kc_pg_dsn, tenant=tenant, source="kc-pg", state=state, asset="keycloak-postgres", now=ts,
            )
            by_src["kc-pg"] = evs
            snaps["pg"] = sn
            if sn.get("query_latency_ms") is not None:
                pg_latencies.append(float(sn["query_latency_ms"]))
        if "kc-logs" not in skip:
            evs, cnts = collect_log_file_observations(
                {"keycloak-server": kc_log, "keycloak-audit-exporter": audit_log},
                tenant=tenant, source="kc-logs", state=state, now=ts,
            )
            by_src["kc-logs"] = evs
            snaps["logs"] = cnts
        if "kc-host" not in skip and "kc-net" not in skip:
            pids = [kc_proc.pid] if (kc_proc and kc_proc.poll() is None) else [os.getpid()]
            me, ne, hs = collect_host_and_network_observations(
                tenant=tenant, metric_source="kc-host", net_source="kc-net",
                state=state, pids=pids, ports={18080, 19000, kc_pg_port},
                metric_asset="keycloak-server", net_asset="keycloak-server",
                peer_asset="keycloak-postgres", now=ts,
            )
            by_src["kc-host"] = me
            by_src["kc-net"] = ne
            snaps["host"] = hs
        state.save(state_file)
        return by_src, snaps

    suite_name = os.environ.get("TITAN_SCENARIO_SUITE", "regression")
    active_scenarios = FRESH_SCENARIOS if suite_name == "fresh" else FROZEN_SCENARIOS
    records: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(base_url=kc_url, timeout=10.0) as client:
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
                    await client.get("/realms/master/.well-known/openid-configuration")
                elif kind == "oidc_check":
                    ro = await client.get("/realms/master/.well-known/openid-configuration")
                    rj = await client.get("/realms/master/protocol/openid-connect/certs")
                    doc = ro.json()
                    jwks = rj.json()
                    oidc_staging_check.update({
                        "issuer_verified": doc.get("issuer"),
                        "pkce_s256_advertised": "S256" in (doc.get("code_challenge_methods_supported") or []),
                        "rs256_advertised": "RS256" in (doc.get("id_token_signing_alg_values_supported") or []),
                        "jwks_key_count": len(jwks.get("keys") or []),
                        "enterprise_g1_status": "BLOCKED",
                    })
                elif kind == "token_issue":
                    for _ in range(int(spec["count"])):
                        rt = await client.post(
                            "/realms/master/protocol/openid-connect/token",
                            data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": kc_admin_pass},
                        )
                        assert rt.status_code == 200 and "access_token" in rt.json()
                elif kind == "concurrent_oidc":
                    n_req = int(spec["requests"])
                    await asyncio.gather(*(client.get("/realms/master/.well-known/openid-configuration") for _ in range(n_req)))
                elif kind == "workload_ramp":
                    for _ in range(int(spec["steps"])):
                        tw = time.perf_counter()
                        await client.get("/realms/master/.well-known/openid-configuration")
                        oidc_latencies.append(round((time.perf_counter() - tw) * 1000.0, 2))
                elif kind == "kc_outage":
                    _stop_proc(kc_proc)
                    kc_proc = None
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    kc_proc = _start_keycloak(kc_home, kc_pg_port, kc_admin_pass, kc_log)
                    await _wait_kc_ready(kc_mgmt, kc_url)
                    r_rec = await client.get("/realms/master/.well-known/openid-configuration")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"keycloak-server": kc_log}, tenant=tenant, source="kc-logs", state=state)
                elif kind in ("pg_outage", "cascade_pg_and_server"):
                    _pg_ctl_cmd(pg_bin, kc_pg_data, kc_pg_port, kc_work / "kc_pg.log", "stop")
                    if kind == "cascade_pg_and_server":
                        with kc_log.open("a", encoding="utf-8") as lf:
                            lf.write(f"{scenario_now.isoformat()} ERROR [keycloak-server] JDBC connection to postgres failed\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, kc_pg_data, kc_pg_port, kc_work / "kc_pg.log", "start")
                    await _wait_kc_ready(kc_mgmt, kc_url)
                    r_rec = await client.get("/realms/master/.well-known/openid-configuration")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"keycloak-server": kc_log}, tenant=tenant, source="kc-logs", state=state)
                elif kind == "fed_down":
                    await fed_proxy.stop()
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    await fed_proxy.start()
                    async with httpx.AsyncClient(timeout=3.0) as fc:
                        rf = await fc.get(f"http://127.0.0.1:{fed_port}/health")
                        recovery_postcond = rf.status_code == 200
                elif kind == "fed_500":
                    fed_proxy.fail_500 = True
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    fed_proxy.fail_500 = False
                    async with httpx.AsyncClient(timeout=3.0) as fc:
                        rf = await fc.get(f"http://127.0.0.1:{fed_port}/health")
                        recovery_postcond = rf.status_code == 200
                elif kind == "app_error_log":
                    with kc_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [keycloak-server] token signing provider exception\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "config_change":
                    with kc_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} INFO Completed loading of configuration file realm config_change\n")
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
                    r_rec = await client.get("/realms/master/.well-known/openid-configuration")
                    recovery_postcond = r_rec.status_code == 200
                elif kind == "missing_telemetry":
                    drop = set(spec["drop_sources"])
                    skip_sources = drop
                    for d_src in drop:
                        state.last_success_by_source.pop(d_src, None)
                    by_src, _ = await _collect_cycle(skip_sources=drop, now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                elif kind == "multi_disjoint":
                    fed_proxy.fail_500 = True
                    with audit_log.open("a", encoding="utf-8") as af:
                        af.write(f"{scenario_now.isoformat()} ERROR [keycloak-audit-exporter] audit sink flush timeout\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    fed_proxy.fail_500 = False
                elif kind == "multi_disjoint_pg_audit":
                    _pg_ctl_cmd(pg_bin, kc_pg_data, kc_pg_port, kc_work / "kc_pg.log", "stop")
                    with audit_log.open("a", encoding="utf-8") as af:
                        af.write(f"{scenario_now.isoformat()} ERROR [keycloak-audit-exporter] audit export queue error\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)
                    _pg_ctl_cmd(pg_bin, kc_pg_data, kc_pg_port, kc_work / "kc_pg.log", "start")
                    await _wait_kc_ready(kc_mgmt, kc_url)
                    r_rec = await client.get("/realms/master/.well-known/openid-configuration")
                    recovery_postcond = r_rec.status_code == 200
                    collect_log_file_observations({"keycloak-server": kc_log}, tenant=tenant, source="kc-logs", state=state)
                elif kind == "multi_disjoint_server_audit":
                    with kc_log.open("a", encoding="utf-8") as lf:
                        lf.write(f"{scenario_now.isoformat()} ERROR [keycloak-server] session store eviction failure\n")
                    with audit_log.open("a", encoding="utf-8") as af:
                        af.write(f"{scenario_now.isoformat()} ERROR [keycloak-audit-exporter] audit destination unreachable\n")
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                if kind in ("healthy", "oidc_check", "token_issue", "concurrent_oidc", "workload_ramp"):
                    by_src, _ = await _collect_cycle(now=scenario_now)
                    await pipeline.ingest_by_source(by_src)

                freshness = collector_freshness_report(state, expected_sources, now=scenario_now)
                pipe_out = await pipeline.run_scenario_pipeline(
                    scenario_id=sid, consumer="kc-qual-consumer", freshness=freshness,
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
                        scenario_id=f"{sid}-cleanup", consumer="kc-qual-consumer",
                        freshness=collector_freshness_report(state, expected_sources, now=datetime.now(UTC)),
                    )
    finally:
        _stop_proc(kc_proc)
        await fed_proxy.stop()
        perf = await pipeline.close()

    dist_sha = hashlib.sha256((kc_home / "bin/kc.sh").read_bytes()).hexdigest()
    fc = forecast_collected_series({"keycloak_oidc_latency_ms": oidc_latencies, "keycloak_pg_latency_ms": pg_latencies})
    report = summarize_qualification(
        app_pin=KEYCLOAK_PIN, scenario_records=records, forecasting_results=fc, perf_summary=perf,
        active_components=[
            "keycloak-26.8.4-quarkus-openjdk21",
            "keycloak-native-postgresql-16",
            "keycloak-oidc-jwks-discovery",
            "keycloak-federation-proxy",
            "opsblaze-native-pg16-titan-ingest",
            "opsblaze-durable-pg16-agentic-control-plane",
        ],
        run_phase=run_phase,
        extra_metadata={
            "os": platform.platform(), "python": platform.python_version(),
            "kc_sh_sha256": dist_sha, "oidc_disposable_staging_check": oidc_staging_check,
            "scenario_suite": suite_name,
            "min_scenarios_required": 20 if suite_name == "fresh" else 30,
        },
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Keycloak Live Qualification ({run_phase}): "
        f"{report['summary']['total_passed']}/{report['summary']['total_scenarios']} passed "
        f"(qualified={report['qualification_passed']}, "
        f"RCA Top-1={report['intelligence_dimensions']['root_cause_analysis']['top1_accuracy']})"
    )
    if os.environ.get("TITAN_STRICT_EXIT", "0") == "1" and not report["qualification_passed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    asyncio.run(main())
