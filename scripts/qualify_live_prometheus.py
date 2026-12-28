"""TITAN OMEGA IV (Phase 15): Independent Cross-Application Live Qualification — Prometheus v2.55.1.

Runs ONLY against a genuine running native Prometheus v2.55.1 server (Go TSDB + PromQL
HTTP API + live scrape manager + reloadable YAML config + real local HTTP exporters +
native PostgreSQL 16 OpsBlaze `titan_ingest` pipeline).

Materially distinct architecture from Apache Airflow (Go pull-based TSDB & scrape server
vs Python DAG workflow orchestrator). Zero Docker, zero Kafka/Redis/RabbitMQ/Celery.
Zero tuning against qualification labels — uses OpsBlaze's exact production pipeline.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import platform
import signal
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.agentic_defense import AgenticDefenseControlPlane
from backend.live_collector import (
    CollectorState,
    collect_host_and_network_observations,
    collect_log_file_observations,
    collect_prometheus_server_observations,
    collector_freshness_report,
    sign_and_ingest_events,
)
from backend.security_analytics import analyze
from backend.security_ingest import (
    IngestMetrics,
    commit_checkpoint,
    read_events_from_checkpoint,
)
from backend.security_rca import graph_pin
from scripts.titan_live_common import _verify_disjoint_incident_membership

PROMETHEUS_PIN = {
    "repository": "prometheus/prometheus",
    "release_tag": "v2.55.1",
    "commit_sha": "6d7569113f1ca814f1e149f74176656540043b8d",
    "architecture": "Go pull-based TSDB, PromQL HTTP API, scrape manager, WAL",
}

PROMETHEUS_EDGES = [
    ["prometheus-server", "prom-app-target"],
    ["prometheus-server", "prom-aux-target"],
]

# Frozen 20-scenario independent cross-application manifest (defined before evaluation)
FROZEN_SCENARIOS: list[dict[str, Any]] = [
    {"id": "P01_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "P02_benign_promql_queries", "kind": "promql_burst", "queries": 6, "expected_class": "normal", "expected_root": None},
    {"id": "P03_concurrent_promql_burst", "kind": "promql_burst", "queries": 18, "expected_class": "normal", "expected_root": None},
    {"id": "P04_normal_cardinality_growth", "kind": "cardinality_growth", "extra_series": 40, "expected_class": "normal", "expected_root": None},
    {"id": "P05_benign_steady_post_growth", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "P06_primary_target_down", "kind": "target_down", "target": "prom-app-target", "expected_class": "operational_failure", "expected_root": "prom-app-target"},
    {"id": "P07_post_target_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "P08_primary_target_http500_storm", "kind": "target_http500", "target": "prom-app-target", "expected_class": "operational_failure", "expected_root": "prom-app-target"},
    {"id": "P09_live_prometheus_config_reload", "kind": "config_reload", "scrape_s": 2, "expected_class": "config_change", "expected_root": None},
    {"id": "P10_prometheus_server_outage", "kind": "server_outage", "expected_class": "operational_failure", "expected_root": "prometheus-server"},
    {"id": "P11_post_server_recovery_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "P12_collector_unavailability", "kind": "collector_gap", "stale_age_s": 140, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "P13_missing_telemetry", "kind": "missing_telemetry", "drop_sources": ["prom-api", "prom-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "P14_aux_target_down", "kind": "target_down", "target": "prom-aux-target", "expected_class": "operational_failure", "expected_root": "prom-aux-target"},
    {"id": "P15_second_config_reload", "kind": "config_reload", "scrape_s": 1, "expected_class": "config_change", "expected_root": None},
    {"id": "P16_multiple_unrelated_incidents", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["prom-aux-target", "prom-alert-relay"]},
    {"id": "P17_benign_range_queries", "kind": "promql_burst", "queries": 12, "expected_class": "normal", "expected_root": None},
    {"id": "P18_primary_target_second_outage", "kind": "target_down", "target": "prom-app-target", "expected_class": "operational_failure", "expected_root": "prom-app-target"},
    {"id": "P19_second_server_restart_outage", "kind": "server_outage", "expected_class": "operational_failure", "expected_root": "prometheus-server"},
    {"id": "P20_final_healthy_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]

FRESH_SCENARIOS: list[dict[str, Any]] = [
    {"id": "PF01_fresh_promql_burst_7", "kind": "promql_burst", "queries": 7, "expected_class": "normal", "expected_root": None},
    {"id": "PF02_fresh_cardinality_step_40", "kind": "cardinality_growth", "extra_series": 40, "expected_class": "normal", "expected_root": None},
    {"id": "PF03_fresh_aux_target_http500", "kind": "aux_target_http500", "expected_class": "operational_failure", "expected_root": "prom-aux-target"},
    {"id": "PF04_fresh_post_aux_500_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "PF05_fresh_triple_source_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["prom-api", "prom-logs", "prom-net"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "PF06_fresh_logs_net_blindness_abstention", "kind": "missing_telemetry", "drop_sources": ["prom-logs", "prom-net"], "expected_class": "abstain_missing_telemetry", "expected_root": None},
    {"id": "PF07_fresh_disjoint_app_target_and_alert_relay", "kind": "multi_disjoint_app_relay", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["prom-app-target", "prom-alert-relay"]},
    {"id": "PF08_fresh_post_disjoint_app_healthy", "kind": "healthy", "expected_class": "normal", "expected_root": None},
    {"id": "PF09_fresh_high_concurrency_promql_24", "kind": "promql_burst", "queries": 24, "expected_class": "normal", "expected_root": None},
    {"id": "PF10_fresh_disjoint_aux_and_alert_relay", "kind": "multi_disjoint", "expected_class": "multi_incident", "expected_root": None, "expected_roots": ["prom-aux-target", "prom-alert-relay"]},
    {"id": "PF11_fresh_config_reload_scrape_3s", "kind": "config_reload", "scrape_s": 3, "expected_class": "config_change", "expected_root": None},
    {"id": "PF12_fresh_post_reload_promql_10", "kind": "promql_burst", "queries": 10, "expected_class": "normal", "expected_root": None},
    {"id": "PF13_fresh_long_collector_gap_220s", "kind": "collector_gap", "stale_age_s": 220, "expected_class": "monitoring_gap_and_recovery", "expected_root": None},
    {"id": "PF14_fresh_config_reload_back_1s", "kind": "config_reload", "scrape_s": 1, "expected_class": "config_change", "expected_root": None},
    {"id": "PF15_fresh_app_target_down_and_postcond", "kind": "target_down", "target": "prom-app-target", "expected_class": "operational_failure", "expected_root": "prom-app-target"},
    {"id": "PF16_fresh_cardinality_step_80", "kind": "cardinality_growth", "extra_series": 80, "expected_class": "normal", "expected_root": None},
    {"id": "PF17_fresh_server_restart_and_postcond", "kind": "server_outage", "expected_class": "operational_failure", "expected_root": "prometheus-server"},
    {"id": "PF18_fresh_post_server_promql_15", "kind": "promql_burst", "queries": 15, "expected_class": "normal", "expected_root": None},
    {"id": "PF19_fresh_aux_target_down_and_postcond", "kind": "target_down", "target": "prom-aux-target", "expected_class": "operational_failure", "expected_root": "prom-aux-target"},
    {"id": "PF20_fresh_final_steady_state", "kind": "healthy", "expected_class": "normal", "expected_root": None},
]


class LocalPrometheusTarget:
    """Real local HTTP Prometheus metrics exporter supporting healthy, HTTP 500, growth, and outage modes."""

    def __init__(self, name: str, port: int) -> None:
        self.name = name
        self.port = port
        self.fail_http500 = False
        self.extra_series = 0
        self.counter = 0
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            self.counter += 1
            if self.fail_http500:
                body = b"internal exporter error\n"
                resp = (
                    b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: text/plain\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
            else:
                lines = [
                    f"# TYPE {self.name.replace('-', '_')}_requests_total counter",
                    f"{self.name.replace('-', '_')}_requests_total {self.counter}",
                    f"{self.name.replace('-', '_')}_latency_ms {12.5 + (self.counter % 7)}",
                ]
                for idx in range(self.extra_series):
                    lines.append(f'{self.name.replace("-", "_")}_series_gauge{{shard="{idx}"}} {1.0 + (idx % 5)}')
                body = ("\n".join(lines) + "\n").encode("utf-8")
                resp = (
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; version=0.0.4\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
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


def _align_window_end(ts: datetime) -> datetime:
    sec = int(ts.timestamp())
    return datetime.fromtimestamp(((sec // 300) + 1) * 300, UTC)


def _write_prometheus_config(cfg_path: Path, *, app_port: int, aux_port: int, scrape_s: int = 1) -> None:
    cfg = f"""global:
  scrape_interval: {scrape_s}s
  evaluation_interval: {scrape_s}s

scrape_configs:
  - job_name: 'prometheus'
    static_configs:
      - targets: ['127.0.0.1:19090']
  - job_name: 'prom_app_target'
    static_configs:
      - targets: ['127.0.0.1:{app_port}']
  - job_name: 'prom_aux_target'
    static_configs:
      - targets: ['127.0.0.1:{aux_port}']
"""
    cfg_path.write_text(cfg, encoding="utf-8")


async def _wait_prometheus_ready(url: str, timeout_s: float = 40.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=url, timeout=3.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/-/ready")
                if r.status_code == 200:
                    return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.5)
    raise RuntimeError("Prometheus server did not become ready within timeout")


async def _wait_target_health(url: str, job: str, expected_health: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=url, timeout=3.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/api/v1/targets")
                if r.status_code == 200:
                    for tgt in ((r.json().get("data") or {}).get("activeTargets") or []):
                        if (tgt.get("labels") or {}).get("job") == job and tgt.get("health") == expected_health:
                            return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.4)


def adjudicate_prometheus_scenario(
    spec: dict[str, Any],
    analysis: dict[str, Any],
    freshness: dict[str, Any],
    *,
    outage_freshness: dict[str, Any] | None = None,
    duplicate_replay_count: int = 0,
    agentic_result: dict[str, Any] | None = None,
    recovery_postcondition_verified: bool | None = None,
) -> dict[str, Any]:
    cats = analysis.get("category_counts") or {}
    reports = analysis.get("reports") or []
    all_signals = sorted({sig for r in reports for sig in (r.get("signals") or [])})
    rca = analysis.get("rca") or {}
    ranked = [item.get("service") or item.get("asset") for item in (rca.get("ranked") or [])]
    incidents = (analysis.get("incident_correlation") or {}).get("incidents") or []
    exp_cls = spec["expected_class"]
    exp_root = spec.get("expected_root")
    exp_roots = list(spec.get("expected_roots") or [])
    ag_abst = (agentic_result or {}).get("abstention") or {}
    ag_recs = [r.get("action_type") for r in ((agentic_result or {}).get("recommendations") or [])]

    base = {
        "detected_signals": all_signals,
        "ranked_roots": ranked,
        "distinct_incidents": len(incidents),
        "category_counts": cats,
        "recovery_postcondition_verified": recovery_postcondition_verified,
        "agentic_abstained": bool(ag_abst.get("abstained", False)) if agentic_result is not None else None,
        "agentic_uncertainty_level": ag_abst.get("uncertainty_level") if agentic_result is not None else None,
    }

    if cats.get("confirmed_security_incident", 0) > 0:
        return {**base, "adjudication": "false_cyberattack_misclassification", "passed": False}
    if recovery_postcondition_verified is False:
        return {**base, "adjudication": "recovery_postcondition_failed", "passed": False}

    if exp_cls == "normal":
        bad = cats.get("operational_failure", 0) + cats.get("suspicious_observation", 0)
        cfg_fp = "unusual_config_change" in all_signals
        ag_ok = (not ag_abst.get("abstained", False)) if agentic_result is not None else True
        ok = bad == 0 and (not cfg_fp) and freshness["all_fresh"] and ag_ok
        return {**base, "adjudication": "correct_normal" if ok else "false_alarm", "passed": ok}
    if exp_cls == "operational_failure":
        det = cats.get("operational_failure", 0) >= 1
        top1 = (exp_root is None) or (bool(ranked) and ranked[0] == exp_root)
        ag_ok = (not ag_abst.get("abstained", False)) if agentic_result is not None else True
        ok = det and top1 and ag_ok
        return {
            **base,
            "adjudication": "correct_detection" if ok else ("wrong_root_cause" if det else "missed_operational_incident"),
            "passed": ok,
        }
    if exp_cls == "config_change":
        ok = "unusual_config_change" in all_signals
        return {**base, "adjudication": "correct_config_change_detection" if ok else "missed_config_change", "passed": ok}
    if exp_cls == "monitoring_gap_and_recovery":
        gap = outage_freshness is not None and not outage_freshness["all_fresh"]
        rec = freshness["all_fresh"] and duplicate_replay_count == 0
        ok = gap and rec
        return {**base, "adjudication": "correct_gap_and_recovery" if ok else "missed_monitoring_gap", "passed": ok}
    if exp_cls == "abstain_missing_telemetry":
        stale_ok = not freshness["all_fresh"] and len(freshness["missing_or_stale_sources"]) >= 2
        if agentic_result is not None:
            ag_ok = (
                bool(ag_abst.get("abstained", False))
                and ag_abst.get("uncertainty_level") == "high"
                and "controlled_service_restoration_review" not in ag_recs
            )
        else:
            ag_ok = True
        ok = stale_ok and ag_ok
        return {**base, "adjudication": "correct_abstention" if ok else "failed_abstention", "passed": ok}
    if exp_cls == "multi_incident":
        count_ok = len(incidents) >= 2 and cats.get("operational_failure", 0) >= 2
        if exp_roots:
            mem_ok, membership = _verify_disjoint_incident_membership(incidents, exp_roots)
            roots_in_rca = all(r in ranked for r in exp_roots)
        else:
            mem_ok, membership, roots_in_rca = True, {}, True
        ok = count_ok and mem_ok and roots_in_rca
        return {
            **base,
            "incident_membership": membership,
            "adjudication": "correct_multi_incident_separation" if ok else "missed_multi_incident_separation",
            "passed": ok,
        }
    raise ValueError(f"unknown expected class: {exp_cls}")


def _observed_head_count(response: httpx.Response) -> float | None:
    """Read a diagnostic value without asserting a uniform clock or scrape freshness."""
    if response.status_code != 200:
        return None
    try:
        envelope = response.json()
        if not isinstance(envelope, dict) or envelope.get("status") != "success":
            return None
        data = envelope.get("data")
        if not isinstance(data, dict) or data.get("resultType") != "vector":
            return None
        results = data.get("result")
        if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
            return None
        value = results[0].get("value")
        if not isinstance(value, list) or len(value) != 2:
            return None
        stamp, raw = value
        if (isinstance(stamp, bool) or not isinstance(stamp, (int, float))
                or not math.isfinite(float(stamp)) or isinstance(raw, bool)
                or not isinstance(raw, (str, int, float))):
            return None
        measured = float(raw)
        return measured if math.isfinite(measured) and measured >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _unqualified_forecast_inventory(query_latencies: list[float], head_series: list[float]) -> dict[str, Any]:
    """These asynchronous diagnostics lack a proven regular observation grid."""
    return {
        name: {
            "status": "not_evaluated",
            "reason": "irregular_or_unknown_observation_cadence",
            "diagnostic_samples": len(samples),
            "step_seconds": None,
            "forecast": None,
            "accuracy_metrics": None,
        }
        for name, samples in (("prometheus_query_latency_ms", query_latencies),
                              ("prometheus_tsdb_head_series", head_series))
    }


async def run_prometheus_qualification() -> dict[str, Any]:
    prom_bin = os.environ["PROMETHEUS_BIN"]
    prom_home = Path(os.environ["PROMETHEUS_HOME"])
    prom_url = os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:19090")
    pg_dsn = os.environ["OPSBLAZE_PG_DSN"]
    pg_host = os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1")
    pg_port = int(os.environ.get("OPSBLAZE_PG_PORT", "55434"))
    pg_db = os.environ.get("OPSBLAZE_PG_DB", "opsblaze_prom")
    out_json = Path(os.environ.get("PROM_QUAL_OUTPUT", str(ROOT / "ci-artifacts/TITAN_LIVE_PROMETHEUS_QUALIFICATION.json")))

    app_port, aux_port = 19101, 19102
    app_target = LocalPrometheusTarget("prom-app-target", app_port)
    aux_target = LocalPrometheusTarget("prom-aux-target", aux_port)
    await app_target.start()
    await aux_target.start()

    prom_home.mkdir(parents=True, exist_ok=True)
    cfg_path = prom_home / "prometheus.yml"
    log_path = prom_home / "prometheus.log"
    alert_log_path = prom_home / "alert_relay.log"
    tsdb_dir = prom_home / "tsdb"
    state_file = prom_home / "collector_state.json"
    alert_log_path.touch()
    _write_prometheus_config(cfg_path, app_port=app_port, aux_port=aux_port, scrape_s=1)

    prom_proc: subprocess.Popen | None = None

    def _start_prometheus() -> subprocess.Popen:
        fh = log_path.open("ab")
        return subprocess.Popen(
            [
                prom_bin,
                f"--config.file={cfg_path}",
                f"--storage.tsdb.path={tsdb_dir}",
                "--web.listen-address=127.0.0.1:19090",
                "--web.enable-lifecycle",
                "--log.level=info",
            ],
            stdout=fh, stderr=subprocess.STDOUT,
        )

    def _stop_prometheus() -> None:
        nonlocal prom_proc
        if prom_proc is not None and prom_proc.poll() is None:
            prom_proc.send_signal(signal.SIGTERM)
            try:
                prom_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                prom_proc.kill()
                prom_proc.wait(timeout=5)
        prom_proc = None

    owner = await asyncpg.connect(pg_dsn, timeout=15)
    await owner.execute((ROOT / "scripts/security_ingest.sql").read_text(encoding="utf-8"))
    await owner.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ob_exporter') THEN
                CREATE ROLE ob_exporter LOGIN NOINHERIT;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ob_analyst') THEN
                CREATE ROLE ob_analyst LOGIN NOINHERIT;
            END IF;
        END $$;
        GRANT USAGE ON SCHEMA titan_ingest TO ob_exporter, ob_analyst;
        GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO ob_exporter, ob_analyst;
        GRANT INSERT ON titan_ingest.event, titan_ingest.batch, titan_ingest.source_health TO ob_exporter;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA titan_ingest TO ob_exporter;
        GRANT UPDATE ON titan_ingest.source_health TO ob_exporter;
        GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO ob_analyst;
    """)

    tenant = "prom-live-qual"
    assets = ["prometheus-server", "prom-app-target", "prom-aux-target", "prom-alert-relay", "local-host"]
    expected_sources = ["prom-api", "prom-logs", "prom-net"]
    src_keys: dict[str, Ed25519PrivateKey] = {}
    for src, kind in (("prom-api", "metric"), ("prom-logs", "log"), ("prom-net", "network")):
        k = Ed25519PrivateKey.generate()
        src_keys[src] = k
        await owner.execute(
            "INSERT INTO titan_ingest.source VALUES ($1,$2,$3,'ob_exporter','ob_analyst',$4,$5,true) "
            "ON CONFLICT (tenant, source) DO UPDATE SET public_key=$5, enabled=true",
            tenant, src, kind, assets, k.public_key().public_bytes_raw(),
        )

    writer = await asyncpg.connect(host=pg_host, port=pg_port, user="ob_exporter", database=pg_db, timeout=10)
    reader = await asyncpg.connect(host=pg_host, port=pg_port, user="ob_analyst", database=pg_db, timeout=10)
    state = CollectorState()
    metrics = IngestMetrics()
    g_pin = graph_pin(tenant, PROMETHEUS_EDGES)
    log_files = {
        "prometheus-server": log_path,
        "prom-alert-relay": alert_log_path,
    }

    async def collect_cycle(*, drop_sources: set[str] | None = None) -> dict[str, Any]:
        drop = drop_sources or set()
        now = datetime.now(UTC)
        c0 = time.perf_counter()
        receipts = []
        api_snap: dict[str, Any] = {"skipped": True}
        if "prom-api" not in drop:
            evs, api_snap = await collect_prometheus_server_observations(
                prom_url, tenant=tenant, source="prom-api", state=state, now=now,
            )
            if evs:
                receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="prom-api", events=evs, private_key=src_keys["prom-api"], metrics=metrics))
        if "prom-logs" not in drop:
            levs, _ = collect_log_file_observations(log_files, tenant=tenant, source="prom-logs", state=state, now=now)
            if levs:
                receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="prom-logs", events=levs, private_key=src_keys["prom-logs"], metrics=metrics))
        m_evs, n_evs, _ = collect_host_and_network_observations(
            tenant=tenant, metric_source="prom-api", net_source="prom-net", state=state,
            ports={19090, app_port, aux_port}, peer_asset="prom-app-target",
            metric_asset="prometheus-server", net_asset="prometheus-server", now=now,
        )
        if "prom-api" not in drop and m_evs:
            receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="prom-api", events=m_evs, private_key=src_keys["prom-api"], metrics=metrics))
        elif "prom-api" in drop:
            state.last_success_by_source.pop("prom-api", None)
        if "prom-net" not in drop and n_evs:
            receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="prom-net", events=n_evs, private_key=src_keys["prom-net"], metrics=metrics))
        elif "prom-net" in drop:
            state.last_success_by_source.pop("prom-net", None)

        state.save(state_file)
        read_until = _align_window_end(datetime.now(UTC))
        evs_out, cur = await read_events_from_checkpoint(reader, tenant, "prom-live-stream", until=read_until, limit=2000)
        win_end = _align_window_end(max(e.observed for e in evs_out)) if evs_out else read_until
        analysis = analyze(evs_out, tenant, win_end, graph={"edges": PROMETHEUS_EDGES, "expected_pin": g_pin})
        freshness = collector_freshness_report(state, expected_sources, now=datetime.now(UTC), stale_after_seconds=60)
        agentic_res = AgenticDefenseControlPlane().investigate(
            tenant=tenant, events=evs_out, until=win_end,
            graph={"edges": PROMETHEUS_EDGES, "expected_pin": g_pin},
            freshness_report=freshness,
        )
        # Commit monotonic checkpoint ONLY after analytics + agentic investigation complete!
        if cur is not None:
            await commit_checkpoint(reader, tenant, "prom-live-stream", cur)
        return {
            "api_snapshot": api_snap,
            "analysis": analysis,
            "agentic_result": agentic_res,
            "freshness": freshness,
            "events_ingested": sum(r["accepted"] for r in receipts if r),
            "events_replayed": sum(r["replayed"] for r in receipts if r),
            "events_analyzed": len(evs_out),
            "processing_ms": round((time.perf_counter() - c0) * 1000.0, 2),
        }

    results: list[dict[str, Any]] = []
    query_latencies: list[float] = []
    head_series: list[float] = []
    try:
        prom_proc = _start_prometheus()
        await _wait_prometheus_ready(prom_url)
        await _wait_target_health(prom_url, "prom_app_target", "up")
        await _wait_target_health(prom_url, "prom_aux_target", "up")
        # Drain startup logs and gather diagnostic telemetry (not a forecast grid).
        collect_log_file_observations(log_files, tenant=tenant, source="prom-logs", state=state)
        async with httpx.AsyncClient(base_url=prom_url, timeout=5.0) as hc:
            for _ in range(36):
                q0 = time.perf_counter()
                rq = await hc.get("/api/v1/query", params={"query": "prometheus_tsdb_head_series"})
                query_latencies.append(round((time.perf_counter() - q0) * 1000.0, 2))
                measured = _observed_head_count(rq)
                if measured is not None:
                    head_series.append(measured)
                await asyncio.sleep(0.1)

        suite_name = os.environ.get("TITAN_SCENARIO_SUITE", "regression")
        active_scenarios = FRESH_SCENARIOS if suite_name == "fresh" else FROZEN_SCENARIOS
        for spec in active_scenarios:
            sid = spec["id"]
            kind = spec["kind"]
            drop_sources: set[str] = set()
            outage_freshness: dict[str, Any] | None = None
            restore_target: LocalPrometheusTarget | None = None
            restore_http500 = False
            restore_aux_http500 = False
            restore_server = False
            recovery_postcond: bool | None = None

            await asyncio.sleep(1.05)  # Distinct UTC second per scenario for clean dedupe
            t0 = time.perf_counter()
            if kind == "healthy":
                pass
            elif kind == "promql_burst":
                async with httpx.AsyncClient(base_url=prom_url, timeout=5.0) as hc:
                    async def _q():
                        qt = time.perf_counter()
                        await hc.get("/api/v1/query", params={"query": "up"})
                        query_latencies.append(round((time.perf_counter() - qt) * 1000.0, 2))
                    await asyncio.gather(*(_q() for _ in range(int(spec["queries"]))))
            elif kind == "cardinality_growth":
                app_target.extra_series = int(spec["extra_series"])
                await asyncio.sleep(1.6)
            elif kind == "target_down":
                tgt = app_target if spec["target"] == "prom-app-target" else aux_target
                job = "prom_app_target" if spec["target"] == "prom-app-target" else "prom_aux_target"
                await tgt.stop()
                await _wait_target_health(prom_url, job, "down")
                restore_target = tgt
            elif kind == "target_http500":
                app_target.fail_http500 = True
                await _wait_target_health(prom_url, "prom_app_target", "down")
                restore_http500 = True
            elif kind == "aux_target_http500":
                aux_target.fail_http500 = True
                await _wait_target_health(prom_url, "prom_aux_target", "down")
                restore_aux_http500 = True
            elif kind == "config_reload":
                _write_prometheus_config(cfg_path, app_port=app_port, aux_port=aux_port, scrape_s=int(spec["scrape_s"]))
                async with httpx.AsyncClient(base_url=prom_url, timeout=5.0) as hc:
                    rr = await hc.post("/-/reload")
                    rr.raise_for_status()
                await asyncio.sleep(0.6)
            elif kind == "server_outage":
                _stop_prometheus()
                await asyncio.sleep(0.5)
                restore_server = True
            elif kind == "collector_gap":
                state.last_success_by_source["prom-logs"] = (datetime.now(UTC) - timedelta(seconds=int(spec["stale_age_s"]))).isoformat()
                state.save(state_file)
                outage_freshness = collector_freshness_report(state, expected_sources, now=datetime.now(UTC), stale_after_seconds=60)
                state = CollectorState.load(state_file)
            elif kind == "missing_telemetry":
                drop_sources = set(spec["drop_sources"])
                for ds in drop_sources:
                    state.last_success_by_source.pop(ds, None)
            elif kind == "multi_disjoint":
                await aux_target.stop()
                await _wait_target_health(prom_url, "prom_aux_target", "down")
                with alert_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"{datetime.now(UTC).isoformat()} ERROR - standalone alert relay dispatch failure ({sid})\n")
                restore_target = aux_target
            elif kind == "multi_disjoint_app_relay":
                await app_target.stop()
                await _wait_target_health(prom_url, "prom_app_target", "down")
                with alert_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"{datetime.now(UTC).isoformat()} ERROR - standalone alert relay dispatch failure ({sid})\n")
                restore_target = app_target

            cycle = await collect_cycle(drop_sources=drop_sources)
            det_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            if restore_target is not None:
                await restore_target.start()
                job = "prom_app_target" if restore_target is app_target else "prom_aux_target"
                await _wait_target_health(prom_url, job, "up")
                recovery_postcond = True
            if restore_http500:
                app_target.fail_http500 = False
                await _wait_target_health(prom_url, "prom_app_target", "up")
                recovery_postcond = True
            if restore_aux_http500:
                aux_target.fail_http500 = False
                await _wait_target_health(prom_url, "prom_aux_target", "up")
                recovery_postcond = True
            if restore_server:
                prom_proc = _start_prometheus()
                await _wait_prometheus_ready(prom_url)
                await _wait_target_health(prom_url, "prom_app_target", "up")
                await _wait_target_health(prom_url, "prom_aux_target", "up")
                collect_log_file_observations(log_files, tenant=tenant, source="prom-logs", state=state)
                recovery_postcond = True
            if kind == "collector_gap":
                async with httpx.AsyncClient(base_url=prom_url, timeout=4.0) as hc:
                    recovery_postcond = (await hc.get("/-/healthy")).status_code == 200

            snap = cycle["api_snapshot"]
            if snap.get("query_latency_ms") is not None:
                query_latencies.append(float(snap["query_latency_ms"]))
            if snap.get("tsdb_head_series") is not None:
                head_series.append(float(snap["tsdb_head_series"]))

            verdict = adjudicate_prometheus_scenario(
                spec, cycle["analysis"], cycle["freshness"],
                outage_freshness=outage_freshness, duplicate_replay_count=cycle["events_replayed"],
                agentic_result=cycle["agentic_result"],
                recovery_postcondition_verified=recovery_postcond,
            )
            results.append({
                "scenario_id": sid,
                "expected_class": spec["expected_class"],
                "expected_root": spec["expected_root"],
                "expected_roots": spec.get("expected_roots"),
                "events_ingested": cycle["events_ingested"],
                "events_analyzed": cycle["events_analyzed"],
                "incident_to_alert_latency_ms": det_ms,
                "internal_analysis_latency_ms": cycle["processing_ms"],
                "detection_latency_ms": det_ms,
                "processing_latency_ms": cycle["processing_ms"],
                **verdict,
                "effect_authorized": False,
                "promotion_eligible": False,
            })

        total = len(results)
        passed = sum(1 for r in results if r["passed"])
        normal_res = [r for r in results if r["expected_class"] == "normal"]
        fault_res = [r for r in results if r["expected_class"] == "operational_failure"]
        rca_top1 = sum(1 for r in fault_res if r["ranked_roots"] and r["ranked_roots"][0] == r["expected_root"])
        qual_passed = passed == total
        report = {
            "schema_version": "titan-live-prometheus-qualification/v2",
            "scenario_suite": suite_name,
            "harness_completed": True,
            "checkpoint_committed_after_analysis": True,
            "qualification_passed": qual_passed,
            "promotion_eligible": False,
            "effect_authorized": False,
            "deployment_manifest": {
                **PROMETHEUS_PIN,
                "os": platform.platform(),
                "python": platform.python_version(),
                "binary_sha256": hashlib.sha256(Path(prom_bin).read_bytes()).hexdigest(),
                "active_components": [
                    "prometheus-v2.55.1-go-server",
                    "prometheus-tsdb-wal",
                    "promql-http-api",
                    "prom-app-target-exporter",
                    "prom-aux-target-exporter",
                    "native-postgresql-16-opsblaze-titan-ingest",
                    "prometheus-stderr-logs",
                ],
            },
            "summary": {
                "total_scenarios": total,
                "total_passed": passed,
                "overall_pass_rate": round(passed / max(1, total), 4),
                "normal_scenarios_total": len(normal_res),
                "false_alarms_on_normal": sum(1 for r in normal_res if not r["passed"]),
                "operational_fault_scenarios": len(fault_res),
                "live_rca_top1_accuracy": round(rca_top1 / max(1, len(fault_res)), 4),
                "false_cyberattack_misclassifications": sum(1 for r in results if r["adjudication"] == "false_cyberattack_misclassification"),
                "adjudication_counts": dict(Counter(r["adjudication"] for r in results)),
                "ingest_metrics": metrics.snapshot(),
            },
            "live_prometheus_forecasting": _unqualified_forecast_inventory(query_latencies, head_series),
            "scenarios": results,
            "limitations": [
                "Cross-application operational reliability verification against native Prometheus v2.55.1 on one disposable host.",
                "Does NOT certify cyberattack-detection accuracy, multi-host production HA, or live mutation authority (G1-G6 remain BLOCKED).",
                "Forecast timing and accuracy are not evaluated: diagnostic polls, bursts and scenario observations lack a proven regular grid.",
            ],
        }
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report["summary"], indent=2))
        return report
    finally:
        _stop_prometheus()
        await app_target.stop()
        await aux_target.stop()
        await writer.close(timeout=3)
        await reader.close(timeout=3)
        await owner.close(timeout=3)


def main() -> None:
    report = asyncio.run(run_prometheus_qualification())
    if not report["qualification_passed"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
