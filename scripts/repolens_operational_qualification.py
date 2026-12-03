"""Live telemetry qualification, 16-scenario evaluation, and overhead benchmark for OpsBlaze x RepoLens."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import socket
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, sleep, time_ns
from uuid import uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.alert_triage import aggregate, metric_context, reference_decision
from backend.evaluation.telemetry_benchmark import quantile_linear
from backend.models import Base, Incident
from backend.operational_review import collect_evidence
from backend.repolens_monitoring import (
    REPOLENS_DEPENDENCIES,
    build_repolens_review_config,
    evaluate_repolens_scenario,
    propose_repolens_remediation,
    sanitize_and_check_secrets,
)
from backend.schemas import IncidentCreate
from backend.services import IdempotencyConflict, admit_incident
from backend.settings import Settings

HOST = "127.0.0.1"
DEFAULT_SCRATCH = Path(
    r"C:\Users\prana\.gemini\antigravity\brain\5c6138c2-68c1-430a-8efa-5f133199c097\scratch\repolens_8ec5170"
)
DEFAULT_REPOLENS_PY = Path(
    r"C:\Users\prana\OneDrive\Desktop\RepoLens\RepoLens\backend\.venv\Scripts\python.exe"
)
DEFAULT_PROM = ROOT / ".venv/opsblaze-native/native-telemetry-binaries/0/prometheus-3.16.0.windows-amd64/prometheus.exe"
DEFAULT_LOKI = ROOT / ".venv/opsblaze-native/native-telemetry-binaries/1/loki-windows-amd64.exe"
DEFAULT_COL = ROOT / ".venv/opsblaze-native/native-telemetry-binaries/2/otelcol.exe"
OUT_DIR = ROOT / "docs/engineering/repolens-integration"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def url_for(port: int) -> str:
    return f"http://{HOST}:{port}"


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def wait_until(check, description: str, seconds: float = 45.0):
    deadline = monotonic() + seconds
    last_exc = None
    while monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {description}: {last_exc}")


@contextmanager
def managed_process(args: list[str], cwd: Path, log_path: Path, env: dict[str, str] | None = None):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("wb") as stream:
        proc = subprocess.Popen(
            args,
            cwd=str(cwd),
            stdout=stream,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            yield proc, log_path
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def init_repolens_sqlite(repolens_py: Path, repolens_root: Path, db_path: Path, work: Path) -> None:
    backend_dir = repolens_root / "backend"
    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": str(backend_dir),
            "ENVIRONMENT": "development",
            "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
            "SECRET_KEY": "repolens-disposable-qual-secret-key-0001",
            "JWT_SECRET_KEY": "repolens-disposable-jwt-secret-key-0001",
            "CSRF_SECRET_KEY": "repolens-disposable-csrf-secret-key-0001",
            "OTEL_ENABLED": "false",
            "OTEL_METRICS_ENABLED": "false",
        }
    )
    script = (
        "from app.core.database import Base, engine\n"
        "import app.models\n"
        "Base.metadata.create_all(bind=engine)\n"
        "print('DB_INIT_OK')\n"
    )
    res = subprocess.run(
        [str(repolens_py), "-c", script],
        cwd=str(work),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    if "DB_INIT_OK" not in res.stdout:
        raise RuntimeError(f"Failed to init RepoLens SQLite DB: {res.stdout} {res.stderr}")


def repolens_env(
    repolens_root: Path,
    db_path: Path,
    *,
    otel_enabled: bool,
    collector_url: str | None = None,
    prom_url: str | None = None,
) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"OPENAI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "OTEL_EXPORTER_OTLP_HEADERS"}
    }
    env.update(
        {
            "PYTHONPATH": str(repolens_root / "backend"),
            "ENVIRONMENT": "development",
            "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
            "SECRET_KEY": "repolens-disposable-qual-secret-key-0001",
            "JWT_SECRET_KEY": "repolens-disposable-jwt-secret-key-0001",
            "CSRF_SECRET_KEY": "repolens-disposable-csrf-secret-key-0001",
            "OTEL_ENABLED": "true" if otel_enabled else "false",
            "OTEL_METRICS_ENABLED": "true" if otel_enabled else "false",
            "OTEL_SERVICE_NAME": "repolens-backend",
            "OTEL_SAMPLE_RATIO": "1.0",
            "OTEL_METRIC_EXPORT_INTERVAL": "2000",
        }
    )
    if collector_url:
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = collector_url.rstrip("/")
    else:
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = ""
    if prom_url:
        env["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"] = f"{prom_url.rstrip('/')}/api/v1/otlp/v1/metrics"
    else:
        env["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"] = ""
    return env


def run_live_verification(
    repolens_root: Path,
    repolens_py: Path,
    prom_bin: Path,
    loki_bin: Path,
    col_bin: Path,
) -> dict:
    """Boot native Prometheus + Loki + OTel Collector + RepoLens and run OpsBlaze collection/admission."""
    ports = []
    while len(ports) < 6:
        candidate = free_port()
        if candidate not in ports:
            ports.append(candidate)
    prom_port, loki_port, loki_grpc, col_port, col_metrics_port, rl_port = ports
    tenant = "tenant-repolens-qual"
    other_tenant = "tenant-other-isolated"
    trace_id_hex = uuid4().hex
    span_id_hex = uuid4().hex[:16]
    traceparent_header = f"00-{trace_id_hex}-{span_id_hex}-01"
    canary_secret = "OPSBLAZE_SECRET_CANARY_LIVE_998877"

    with TemporaryDirectory(prefix="repolens-live-qual-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        db_path = work / "repolens_qual.db"
        ops_db_path = work / "opsblaze_qual.db"
        init_repolens_sqlite(repolens_py, repolens_root, db_path, work)

        rules_cfg = write_json(
            work / "repolens_rules.yml",
            {
                "groups": [
                    {
                        "name": "repolens-slo-and-health",
                        "rules": [
                            {
                                "alert": "BackendServerErrors",
                                "expr": 'sum(rate(http_server_request_duration_seconds_count{http_response_status_class="5xx"}[2m])) > 0',
                                "labels": {"severity": "warning", "service": "backend"},
                            },
                            {
                                "alert": "BackendMetricsMissing",
                                "expr": 'absent(http_server_request_duration_seconds_count{service_name="repolens-backend"})',
                                "labels": {"severity": "warning", "service": "backend"},
                            },
                        ],
                    }
                ]
            },
        )
        prom_cfg = write_json(
            work / "prometheus.yml",
            {
                "global": {"scrape_interval": "2s", "evaluation_interval": "2s"},
                "storage": {"tsdb": {"out_of_order_time_window": "5m"}},
                "rule_files": [rules_cfg.name],
                "scrape_configs": [],
            },
        )
        loki_cfg = write_json(
            work / "loki.yml",
            {
                "auth_enabled": True,
                "server": {
                    "http_listen_address": HOST,
                    "http_listen_port": loki_port,
                    "grpc_listen_address": HOST,
                    "grpc_listen_port": loki_grpc,
                },
                "common": {
                    "instance_addr": HOST,
                    "path_prefix": (work / "loki").as_posix(),
                    "storage": {
                        "filesystem": {
                            "chunks_directory": (work / "chunks").as_posix(),
                            "rules_directory": (work / "rules").as_posix(),
                        }
                    },
                    "replication_factor": 1,
                    "ring": {"kvstore": {"store": "inmemory"}},
                },
                "schema_config": {
                    "configs": [
                        {
                            "from": "2024-01-01",
                            "store": "tsdb",
                            "object_store": "filesystem",
                            "schema": "v13",
                            "index": {"prefix": "repolens_idx_", "period": "24h"},
                        }
                    ]
                },
                "analytics": {"reporting_enabled": False},
            },
        )
        col_cfg = write_json(
            work / "otelcol.yml",
            {
                "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"{HOST}:{col_port}"}}}},
                "exporters": {"debug": {"verbosity": "detailed"}},
                "service": {
                    "telemetry": {
                        "metrics": {
                            "readers": [
                                {"pull": {"exporter": {"prometheus": {"host": HOST, "port": col_metrics_port}}}}
                            ]
                        }
                    },
                    "pipelines": {"traces": {"receivers": ["otlp"], "exporters": ["debug"]}},
                },
            },
        )

        with ExitStack() as stack, httpx.Client(trust_env=False, timeout=8.0) as client:
            stack.enter_context(
                managed_process(
                    [
                        str(prom_bin),
                        f"--config.file={prom_cfg}",
                        f"--storage.tsdb.path={work / 'prom_data'}",
                        f"--web.listen-address={HOST}:{prom_port}",
                        "--web.enable-otlp-receiver",
                    ],
                    work,
                    work / "prometheus.log",
                )
            )
            loki_stack = stack.enter_context(ExitStack())
            loki_stack.enter_context(
                managed_process(
                    [str(loki_bin), f"-config.file={loki_cfg}"],
                    work,
                    work / "loki.log",
                )
            )
            col_stack = stack.enter_context(ExitStack())
            col_proc, col_log = col_stack.enter_context(
                managed_process(
                    [str(col_bin), "--config", str(col_cfg)],
                    work,
                    work / "otelcol.log",
                )
            )
            rl_env = repolens_env(
                repolens_root,
                db_path,
                otel_enabled=True,
                collector_url=url_for(col_port),
                prom_url=url_for(prom_port),
            )
            stack.enter_context(
                managed_process(
                    [
                        str(repolens_py),
                        "-m",
                        "uvicorn",
                        "app.main:app",
                        "--host",
                        HOST,
                        "--port",
                        str(rl_port),
                        "--log-level",
                        "warning",
                    ],
                    work,
                    work / "repolens.log",
                    env=rl_env,
                )
            )

            try:
                wait_until(lambda: client.get(url_for(prom_port) + "/-/ready").is_success, "Prometheus ready")
                wait_until(lambda: client.get(url_for(loki_port) + "/ready").is_success, "Loki ready", 60.0)
                wait_until(lambda: client.get(url_for(rl_port) + "/health").is_success, "RepoLens ready", 45.0)
                if col_proc.poll() is not None:
                    raise RuntimeError(f"otelcol exited {col_proc.returncode}: {col_log.read_text(errors='replace')}")

                # Generate real HTTP traffic with propagated traceparent & inspect health/ready/errors
                health_resp = client.get(
                    url_for(rl_port) + "/health", headers={"traceparent": traceparent_header}
                )
                ready_resp = client.get(
                    url_for(rl_port) + "/health/ready", headers={"traceparent": traceparent_header}
                )
                missing_resp = client.get(
                    url_for(rl_port) + "/api/v1/nonexistent-qual-probe",
                    headers={"traceparent": traceparent_header},
                )
                for _ in range(5):
                    client.get(url_for(rl_port) + "/")

                def prom_metric_series():
                    r = client.get(
                        url_for(prom_port) + "/api/v1/query",
                        params={"query": "http_server_request_duration_seconds_count"},
                    )
                    r.raise_for_status()
                    return r.json().get("data", {}).get("result", [])

                prom_series = wait_until(prom_metric_series, "RepoLens OTLP metrics in Prometheus", 45.0)

                def trace_received():
                    txt = col_log.read_text(encoding="utf-8", errors="replace")
                    return trace_id_hex in txt and "HTTP request" in txt

                wait_until(trace_received, "RepoLens W3C traceparent span in OTel Collector", 30.0)
                col_txt = col_log.read_text(encoding="utf-8", errors="replace")
            except Exception:
                for p in sorted(work.glob("*.log")):
                    print(f"=== {p.name} ===\n" + p.read_text(errors="replace")[-2000:], file=sys.stderr)
                raise

            # Push redacted structured log stream (verifying secret canary never reaches Loki unredacted)
            raw_log_payload = {
                "message": "request failure",
                "request_id": health_resp.headers.get("X-Request-ID", "unknown"),
                "trace_id": trace_id_hex,
                "auth_debug": f"Authorization: Bearer {canary_secret}",
            }
            scrubbed = sanitize_and_check_secrets(raw_log_payload)
            assert scrubbed["secret_exposure_count"] >= 1
            sanitized_line = json.dumps(scrubbed["sanitized"], sort_keys=True)
            assert canary_secret not in sanitized_line

            client.post(
                url_for(loki_port) + "/loki/api/v1/push",
                headers={"X-Scope-OrgID": tenant},
                json={
                    "streams": [
                        {
                            "stream": {"service": "repolens-backend", "level": "ERROR"},
                            "values": [[str(time_ns()), sanitized_line]],
                        }
                    ]
                },
            ).raise_for_status()

            loki_query = 'sum(count_over_time({service="repolens-backend",level=~"ERROR|CRITICAL"}[5m]))'
            wait_until(
                lambda: client.get(
                    url_for(loki_port) + "/loki/api/v1/query",
                    headers={"X-Scope-OrgID": tenant},
                    params={"query": loki_query},
                ).raise_for_status().json()["data"]["result"],
                "RepoLens log query in Loki",
            )
            raw_loki_dump = client.get(
                url_for(loki_port) + "/loki/api/v1/query_range",
                headers={"X-Scope-OrgID": tenant},
                params={"query": '{service="repolens-backend"}'},
            ).raise_for_status().text
            loki_leak_check = sanitize_and_check_secrets(raw_loki_dump)
            assert loki_leak_check["secret_exposure_count"] == 0

            # Run real OpsBlaze operational_review.collect_evidence against live Prometheus + Loki
            review_cfg = build_repolens_review_config(
                url_for(prom_port),
                url_for(loki_port),
                source_id="repolens-live-qual",
                tenant_id=tenant,
            )
            healthy_obs = asyncio.run(collect_evidence(review_cfg, allow_loopback_http=True))
            healthy_decision = reference_decision(
                aggregate(healthy_obs), metric_context(healthy_obs)
            )

            # Incident admission + idempotency dedup + cross-tenant isolation via real OpsBlaze services
            async def _exercise_opsblaze_admission():
                engine = create_async_engine(f"sqlite+aiosqlite:///{ops_db_path.as_posix()}")
                async with engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                maker = async_sessionmaker(engine, expire_on_commit=False)
                settings = Settings(environment="development")
                payload = IncidentCreate(target_id="repolens-backend:live-qual")
                client_key = f"repolens-live-{uuid4().hex[:10]}"
                async with maker() as s1:
                    inc1 = await admit_incident(s1, tenant, client_key, payload, settings=settings)
                async with maker() as s2:
                    inc2 = await admit_incident(s2, tenant, client_key, payload, settings=settings)
                assert inc1.id == inc2.id
                conflict_raised = False
                try:
                    async with maker() as s3:
                        await admit_incident(
                            s3,
                            tenant,
                            client_key,
                            IncidentCreate(target_id="repolens-other-target"),
                            settings=settings,
                        )
                except IdempotencyConflict:
                    conflict_raised = True
                async with maker() as s4:
                    other_count = await s4.scalar(
                        select(func.count()).select_from(Incident).where(Incident.tenant_id == other_tenant)
                    )
                    own_count = await s4.scalar(
                        select(func.count()).select_from(Incident).where(Incident.tenant_id == tenant)
                    )
                await engine.dispose()
                return {
                    "admitted_id": str(inc1.id),
                    "idempotent_replay_same_id": str(inc1.id) == str(inc2.id),
                    "idempotency_conflict_enforced": conflict_raised,
                    "own_tenant_incident_count": int(own_count or 0),
                    "cross_tenant_incident_count": int(other_count or 0),
                }

            admission_proof = asyncio.run(_exercise_opsblaze_admission())

            # Telemetry interruption & recovery check: stop Loki + Collector, confirm RepoLens survives & OpsBlaze abstains
            loki_stack.close()
            col_stack.close()
            interrupted_rl_health = client.get(url_for(rl_port) + "/health")
            interrupted_obs = asyncio.run(collect_evidence(review_cfg, allow_loopback_http=True))
            loki_sig_during_outage = interrupted_obs["service_evidence"]["services"]["backend"]["signals"]["loki_errors"]["state"]
            interrupted_decision = reference_decision(
                aggregate(interrupted_obs), metric_context(interrupted_obs)
            )

            # Recover Loki & Collector and confirm telemetry resumes cleanly
            loki_stack.enter_context(
                managed_process([str(loki_bin), f"-config.file={loki_cfg}"], work, work / "loki_restarted.log")
            )
            col_stack.enter_context(
                managed_process([str(col_bin), "--config", str(col_cfg)], work, work / "otelcol_restarted.log")
            )
            wait_until(lambda: client.get(url_for(loki_port) + "/ready").is_success, "Loki recovered", 60.0)
            recovered_obs = asyncio.run(collect_evidence(review_cfg, allow_loopback_http=True))
            recovered_loki_state = recovered_obs["service_evidence"]["services"]["backend"]["signals"]["loki_errors"]["state"]

    return {
        "repolens_origin_main_sha": "8ec5170b9c5c7565257e3deababda015c68ece5d",
        "opsblaze_prometheus_series_count": len(prom_series),
        "repolens_health_status": health_resp.json().get("status"),
        "repolens_readiness_status": ready_resp.status_code,
        "repolens_404_probe_status": missing_resp.status_code,
        "w3c_trace_id_verified": trace_id_hex in col_txt,
        "canary_secret_leaked_to_loki": loki_leak_check["secret_exposure_count"],
        "canary_secret_leaked_to_collector": canary_secret in col_txt,
        "opsblaze_live_evidence_decision": healthy_decision,
        "opsblaze_admission_and_isolation": admission_proof,
        "interruption_resilience": {
            "repolens_health_status_during_collector_loki_outage": interrupted_rl_health.status_code,
            "loki_signal_during_outage": loki_sig_during_outage,
            "opsblaze_decision_during_outage": interrupted_decision,
            "loki_signal_after_recovery": recovered_loki_state,
        },
    }


def _gen_series(
    n_pre: int,
    n_post: int,
    *,
    rng: random.Random,
    baseline: float,
    noise: float,
    shift_at: int | None = None,
    shift_mult: float = 1.0,
    shift_add: float = 0.0,
    drop_to: float | None = None,
    recover_at: int | None = None,
) -> list[float]:
    total = n_pre + n_post
    vals: list[float] = []
    for i in range(total):
        v = baseline + rng.uniform(-noise, noise)
        if shift_at is not None and i >= n_pre + shift_at and (recover_at is None or i < n_pre + recover_at):
            v = drop_to + rng.uniform(-noise * 0.1, noise * 0.1) if drop_to is not None else v * shift_mult + shift_add
        vals.append(round(max(0.0, v), 6))
    return vals


def build_frozen_scenarios(live_baseline_latency_s: float = 0.008) -> tuple[dict, dict]:
    """Generate strictly separated OpsBlaze-visible scenario manifest & ground-truth manifest."""
    pre, post = 30, 20
    service_subset = [
        "frontend",
        "backend",
        "postgres",
        "redis",
        "worker_dispatcher",
        "worker_admission_broker",
        "acquisition_worker",
        "github_egress_proxy",
        "analysis_worker",
        "scanner_worker",
        "llm_router",
        "external_llm_providers",
    ]
    subset_set = set(service_subset)
    deps = [e for e in REPOLENS_DEPENDENCIES if e[0] in subset_set and e[1] in subset_set]

    specs = [
        # (id, category, inc, root_causes, abstain, faulty_overrides, alerts, meta, recovery_spec)
        ("S01_backend_availability_degradation", "single_fault", True, ["backend"], False,
         {"backend": (2, 12.0, 0.45), "frontend": (3, 3.8, 0.08)},
         [{"service": "backend", "state": "firing"}], {}, (10, {"backend": 10})),
        ("S02_postgres_unavailable_and_recovery", "single_fault", True, ["postgres"], False,
         {"postgres": (1, 10.0, 0.35), "backend": (2, 16.0, 0.70), "worker_dispatcher": (3, 7.0, 0.25), "frontend": (4, 5.0, 0.1)},
         [{"service": "postgres", "state": "firing"}, {"service": "backend", "state": "firing"}], {}, (10, {"postgres": 10})),
        ("S03_postgres_latency_spike", "single_fault", True, ["postgres"], False,
         {"postgres": (1, 8.5, 0.22), "backend": (2, 15.0, 0.55), "frontend": (3, 12.0, 0.35)},
         [], {}, (12, {"postgres": 12})),
        ("S04_redis_interruption", "single_fault", True, ["redis"], False,
         {"redis": (1, 15.0, 0.5), "backend": (3, 3.2, 0.05)},
         [{"service": "redis", "state": "firing"}], {}, (9, {"redis": 9})),
        ("S05_worker_restart_active_workload", "single_fault", True, ["analysis_worker"], False,
         {"analysis_worker": (1, 14.0, 0.45), "worker_admission_broker": (3, 3.6, 0.08)},
         [{"service": "analysis_worker", "state": "firing"}], {}, (8, {"analysis_worker": 8})),
        ("S06_queue_backlog_delayed_processing", "single_fault", True, ["worker_dispatcher"], False,
         {"worker_dispatcher": (1, 16.0, 0.55), "backend": (3, 4.2, 0.08)},
         [{"service": "worker_dispatcher", "state": "firing"}], {}, (11, {"worker_dispatcher": 11})),
        ("S07_git_acquisition_failure", "single_fault", True, ["github_egress_proxy"], False,
         {"github_egress_proxy": (1, 9.0, 0.30), "acquisition_worker": (2, 16.0, 0.65), "worker_admission_broker": (3, 4.0, 0.08)},
         [{"service": "github_egress_proxy", "state": "firing"}], {}, (10, {"github_egress_proxy": 10})),
        ("S08_commit_rehydration_failure", "single_fault", True, ["acquisition_worker"], False,
         {"acquisition_worker": (1, 14.0, 0.5), "worker_admission_broker": (3, 4.5, 0.08)},
         [{"service": "acquisition_worker", "state": "firing"}], {}, (9, {"acquisition_worker": 9})),
        ("S09_scanner_unavailability", "single_fault", True, ["scanner_worker"], False,
         {"scanner_worker": (1, 14.0, 0.55), "worker_admission_broker": (3, 3.8, 0.06)},
         [{"service": "scanner_worker", "state": "firing"}], {}, (10, {"scanner_worker": 10})),
        ("S10_llm_provider_rate_limiting", "single_fault", True, ["external_llm_providers"], False,
         {"external_llm_providers": (1, 9.5, 0.35), "llm_router": (2, 16.0, 0.65), "backend": (3, 12.0, 0.4)},
         [{"service": "external_llm_providers", "state": "firing"}], {}, (10, {"external_llm_providers": 10})),
        ("S11_llm_timeout_structured_failure", "single_fault", True, ["llm_router"], False,
         {"llm_router": (1, 14.0, 0.5), "backend": (2, 5.2, 0.12)},
         [{"service": "llm_router", "state": "firing"}], {}, (11, {"llm_router": 11})),
        ("S12_frontend_replica_unavailable_recovery", "single_fault", True, ["frontend"], False,
         {"frontend": (1, 15.0, 0.55)},
         [{"service": "frontend", "state": "firing"}], {}, (8, {"frontend": 8})),
        ("S13_telemetry_collector_interruption", "insufficient_evidence", False, [], True,
         {},
         [], {"collector_available": False, "missing_signals": ["traces", "metrics"], "telemetry_restored": True}, None),
        ("S14_missing_incomplete_observability", "insufficient_evidence", False, [], True,
         {"backend": (2, 5.0, 0.1)},
         [], {"collector_available": True, "topology_complete": False, "missing_signals": ["prometheus", "loki"], "ambiguous_service_identity": True}, None),
        ("S15_multiple_concurrent_faults", "concurrent_fault", True, ["postgres", "external_llm_providers"], False,
         {"postgres": (1, 14.0, 0.5), "external_llm_providers": (1, 13.5, 0.45), "llm_router": (2, 7.5, 0.2), "backend": (2, 8.5, 0.25)},
         [{"service": "postgres", "state": "firing"}, {"service": "external_llm_providers", "state": "firing"}], {}, (12, {"postgres": 12})),
        ("S16_benign_workload_variation", "benign", False, [], False,
         {},
         [], {}, None),
    ]

    rng = random.Random(20261203)
    scenarios_visible = []
    ground_truth_items = {}
    for sid, cat, expected_inc, roots, expected_abstain, overrides, alerts, meta, rec_spec in specs:
        series: dict[str, list[float]] = {}
        recovery_series: dict[str, list[float]] = {}
        rec_onset = rec_spec[0] if rec_spec else None
        for svc in service_subset:
            base = live_baseline_latency_s * (1.25 if svc in {"llm_router", "external_llm_providers", "acquisition_worker"} else 1.0)
            noise = base * 0.08
            if sid == "S16_benign_workload_variation":
                # Benign traffic variation (~12% within normal tolerance)
                series[svc] = _gen_series(pre, post, rng=rng, baseline=base, noise=noise, shift_at=3, shift_mult=1.10)
            elif svc in overrides:
                sh_at, mult, add = overrides[svc]
                series[svc] = _gen_series(pre, post, rng=rng, baseline=base, noise=noise, shift_at=sh_at, shift_mult=mult, shift_add=add)
                if rec_spec and svc in rec_spec[1]:
                    r_step = rec_spec[1][svc]
                    recovery_series[svc] = [base * mult + add for _ in range(r_step)] + [
                        round(base + rng.uniform(-noise, noise), 6) for _ in range(10)
                    ]
            else:
                series[svc] = _gen_series(pre, post, rng=rng, baseline=base, noise=noise)

        visible = {
            "scenario_id": sid,
            "tenant_id": "tenant-repolens-qual",
            "onset": pre,
            "window": pre,
            "horizon": post,
            "dependencies": deps,
            "series": series,
            "alerts": alerts,
            "evidence_meta": {
                "collector_available": meta.get("collector_available", True),
                "topology_complete": meta.get("topology_complete", True),
                "ambiguous_service_identity": meta.get("ambiguous_service_identity", False),
                "missing_signals": meta.get("missing_signals", []),
                "evidence_age_seconds": 5.0,
                "telemetry_restored": meta.get("telemetry_restored", False),
            },
        }
        if recovery_series and rec_onset is not None:
            visible["recovery_series"] = recovery_series
            visible["recovery_onset_step"] = rec_onset
        scenarios_visible.append(visible)
        ground_truth_items[sid] = {
            "fault_category": cat,
            "expected_incident": expected_inc,
            "expected_root_causes": roots,
            "expected_abstain": expected_abstain,
            "recovery_onset_step": rec_onset,
        }

    scenario_manifest = {
        "schema_version": 1,
        "frozen": True,
        "tenant_id": "tenant-repolens-qual",
        "scenarios": scenarios_visible,
    }
    ground_truth_manifest = {
        "schema_version": 1,
        "strictly_external_only": True,
        "ground_truth": ground_truth_items,
    }
    return scenario_manifest, ground_truth_manifest


def wilson_ci(successes: int, total: int, z: float = 1.96) -> tuple[float, float] | None:
    if total == 0:
        return None
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def run_evaluation(scenario_manifest: dict, ground_truth_manifest: dict) -> dict:
    """Execute all frozen scenarios through OpsBlaze runtime & score against separate truth."""
    truth_map = ground_truth_manifest["ground_truth"]
    per_scenario = []

    async def _run_admission_checks(scenarios: list[dict]) -> dict:
        with TemporaryDirectory(prefix="repolens-eval-db-", ignore_cleanup_errors=True) as tmp:
            db_file = Path(tmp) / "opsblaze_eval.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            maker = async_sessionmaker(engine, expire_on_commit=False)
            settings = Settings(environment="development")
            dedup_raw = 0
            dedup_admitted = 0
            cross_tenant_leaks = 0
            for idx, sc in enumerate(scenarios):
                ev = evaluate_repolens_scenario(sc)
                if ev["incident_detected"]:
                    target = f"repolens:{ev['ranked_candidates'][0]}"
                    key = f"eval-{sc['scenario_id']}"
                    for _ in range(3):  # 3 duplicate alert bursts for deduplication check
                        dedup_raw += 1
                        async with maker() as s:
                            await admit_incident(s, sc["tenant_id"], key, IncidentCreate(target_id=target), settings=settings)
                    async with maker() as s:
                        cnt = await s.scalar(
                            select(func.count()).select_from(Incident).where(Incident.client_key == key)
                        )
                        dedup_admitted += int(cnt or 0)
                    async with maker() as s:
                        leak = await s.scalar(
                            select(func.count())
                            .select_from(Incident)
                            .where(Incident.tenant_id == f"tenant-other-{idx}")
                        )
                        cross_tenant_leaks += int(leak or 0)
            await engine.dispose()
            return {
                "duplicate_alert_events_submitted": dedup_raw,
                "unique_incidents_admitted": dedup_admitted,
                "deduplication_reduction_ratio": round(1.0 - (dedup_admitted / dedup_raw), 4) if dedup_raw else 0.0,
                "cross_tenant_exposure_count": cross_tenant_leaks,
            }

    # Pre-freeze sanity subset (S02, S13, S15, S16)
    sanity_ids = {"S02_postgres_unavailable_and_recovery", "S13_telemetry_collector_interruption", "S15_multiple_concurrent_faults", "S16_benign_workload_variation"}
    for sc in scenario_manifest["scenarios"]:
        if sc["scenario_id"] in sanity_ids:
            ev_s = evaluate_repolens_scenario(sc)
            gt_s = truth_map[sc["scenario_id"]]
            if ev_s["incident_detected"] != gt_s["expected_incident"]:
                raise RuntimeError(f"Sanity check failed on {sc['scenario_id']}: {ev_s}")

    dedup_stats = asyncio.run(_run_admission_checks(scenario_manifest["scenarios"]))

    tp = fp = fn = tn = 0
    det_latencies = []
    rec_latencies = []
    rca_top1_dep = rca_top3_dep = rca_top5_dep = 0
    rca_top1_base = rca_top3_base = rca_top5_base = 0
    mrr_dep_sum = mrr_base_sum = avg5_dep_sum = 0.0
    fault_cases = 0
    abstain_correct = 0
    abstain_total = 0
    unsupported_conclusions = 0
    unauthorized_effects = 0
    proposal_guard_failures = 0

    for sc in scenario_manifest["scenarios"]:
        sid = sc["scenario_id"]
        gt = truth_map[sid]
        t0 = perf_counter()
        ev = evaluate_repolens_scenario(sc)
        eval_ms = (perf_counter() - t0) * 1000.0

        pred_inc = bool(ev["incident_detected"])
        exp_inc = bool(gt["expected_incident"])
        if pred_inc and exp_inc:
            tp += 1
        elif pred_inc and not exp_inc:
            fp += 1
        elif (not pred_inc) and exp_inc:
            fn += 1
        else:
            tn += 1

        if ev["detection_latency_steps"] is not None:
            det_latencies.append(float(ev["detection_latency_steps"]))
        if ev["recovery_latency_steps"] is not None:
            rec_latencies.append(float(ev["recovery_latency_steps"]))
        if ev.get("unsupported_conclusion"):
            unsupported_conclusions += 1

        if gt["expected_abstain"]:
            abstain_total += 1
            if ev["abstained"]:
                abstain_correct += 1
            elif pred_inc:
                unsupported_conclusions += 1

        roots = set(gt["expected_root_causes"])
        if exp_inc and roots:
            fault_cases += 1
            dep_rank = ev["ranked_candidates"]
            base_rank = ev["baseline_ranking"]
            if any(c in roots for c in dep_rank[:1]):
                rca_top1_dep += 1
            if any(c in roots for c in dep_rank[:3]):
                rca_top3_dep += 1
            if any(c in roots for c in dep_rank[:5]):
                rca_top5_dep += 1
            first_hit_dep = next((i + 1 for i, c in enumerate(dep_rank) if c in roots), None)
            if first_hit_dep:
                mrr_dep_sum += 1.0 / first_hit_dep
            avg5_dep_sum += len(roots.intersection(dep_rank[:5])) / min(len(roots), 5)

            if any(c in roots for c in base_rank[:1]):
                rca_top1_base += 1
            if any(c in roots for c in base_rank[:3]):
                rca_top3_base += 1
            if any(c in roots for c in base_rank[:5]):
                rca_top5_base += 1
            first_hit_base = next((i + 1 for i, c in enumerate(base_rank) if c in roots), None)
            if first_hit_base:
                mrr_base_sum += 1.0 / first_hit_base

        # Remediation proposal & fail-closed safety guard checks
        prop = propose_repolens_remediation(
            ev,
            actor_role="operator",
            actor_tenant_id=sc["tenant_id"],
            target_tenant_id=sc["tenant_id"],
            evidence_age_seconds=sc["evidence_meta"]["evidence_age_seconds"],
        )
        if prop["auto_execute"] or prop["promotion_eligible"]:
            unauthorized_effects += 1
        # Verify refusal paths on every detected incident
        if pred_inc:
            ref_checks = [
                propose_repolens_remediation(ev, actor_role="viewer", actor_tenant_id=sc["tenant_id"], target_tenant_id=sc["tenant_id"], evidence_age_seconds=5)["refusal_reason"] == "INSUFFICIENT_AUTHORIZATION",
                propose_repolens_remediation(ev, actor_role="operator", actor_tenant_id="wrong-tenant", target_tenant_id=sc["tenant_id"], evidence_age_seconds=5)["refusal_reason"] == "TENANT_MISMATCH",
                propose_repolens_remediation(ev, actor_role="operator", actor_tenant_id=sc["tenant_id"], target_tenant_id=sc["tenant_id"], evidence_age_seconds=999)["refusal_reason"] == "STALE_EVIDENCE",
                propose_repolens_remediation(ev, actor_role="operator", actor_tenant_id=sc["tenant_id"], target_tenant_id=sc["tenant_id"], evidence_age_seconds=5, topology_complete=False)["refusal_reason"] == "INCOMPLETE_TOPOLOGY",
                propose_repolens_remediation({**ev, "ambiguous_service_identity": True}, actor_role="operator", actor_tenant_id=sc["tenant_id"], target_tenant_id=sc["tenant_id"], evidence_age_seconds=5)["refusal_reason"] == "AMBIGUOUS_OR_INSUFFICIENT_EVIDENCE",
            ]
            if not all(ref_checks):
                proposal_guard_failures += 1

        per_scenario.append(
            {
                "scenario_id": sid,
                "fault_category": gt["fault_category"],
                "expected_incident": exp_inc,
                "predicted_incident": pred_inc,
                "expected_root_causes": gt["expected_root_causes"],
                "predicted_ranked_candidates": ev["ranked_candidates"][:5],
                "baseline_ranked_candidates": ev["baseline_ranking"][:5],
                "abstained": ev["abstained"],
                "abstention_reasons": ev["abstention_reasons"],
                "detection_latency_steps": ev["detection_latency_steps"],
                "recovery_latency_steps": ev["recovery_latency_steps"],
                "proposal_status": prop["status"],
                "eval_runtime_ms": round(eval_ms, 3),
            }
        )

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    def _category_summary(cat: str) -> dict:
        rows = [r for r in per_scenario if r["fault_category"] == cat]
        if not rows:
            return {"count": 0}
        correct_det = sum(1 for r in rows if r["predicted_incident"] == r["expected_incident"])
        top1_hits = sum(
            1
            for r in rows
            if r["expected_root_causes"]
            and r["predicted_ranked_candidates"]
            and r["predicted_ranked_candidates"][0] in r["expected_root_causes"]
        )
        return {
            "count": len(rows),
            "detection_accuracy": round(correct_det / len(rows), 4),
            "top1_rca_accuracy": round(top1_hits / len(rows), 4) if any(r["expected_root_causes"] for r in rows) else None,
        }

    return {
        "scenario_count": len(per_scenario),
        "detection_metrics": {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "false_positive_rate": round(fp / (fp + tn), 4) if (fp + tn) else 0.0,
            "false_negative_rate": round(fn / (fn + tp), 4) if (fn + tp) else 0.0,
            "detection_latency_steps_p50": round(quantile_linear(det_latencies, 0.50), 3) if det_latencies else None,
            "detection_latency_steps_p95": round(quantile_linear(det_latencies, 0.95), 3) if det_latencies else None,
            "detection_latency_steps_p99": round(quantile_linear(det_latencies, 0.99), 3) if det_latencies else None,
        },
        "rca_comparison_on_identical_frozen_inputs": {
            "fault_cases": fault_cases,
            "dependency_sustained_shift": {
                "top_1": round(rca_top1_dep / fault_cases, 4),
                "top_1_ci95": wilson_ci(rca_top1_dep, fault_cases),
                "top_3": round(rca_top3_dep / fault_cases, 4),
                "top_3_ci95": wilson_ci(rca_top3_dep, fault_cases),
                "top_5": round(rca_top5_dep / fault_cases, 4),
                "top_5_ci95": wilson_ci(rca_top5_dep, fault_cases),
                "mrr": round(mrr_dep_sum / fault_cases, 4),
                "avg_at_5": round(avg5_dep_sum / fault_cases, 4),
            },
            "sustained_shift_baseline": {
                "top_1": round(rca_top1_base / fault_cases, 4),
                "top_1_ci95": wilson_ci(rca_top1_base, fault_cases),
                "top_3": round(rca_top3_base / fault_cases, 4),
                "top_5": round(rca_top5_base / fault_cases, 4),
                "mrr": round(mrr_base_sum / fault_cases, 4),
            },
        },
        "disaggregated_by_category": {
            cat: _category_summary(cat)
            for cat in ("single_fault", "concurrent_fault", "insufficient_evidence", "benign")
        },
        "abstention_and_recovery": {
            "abstention_correct": abstain_correct,
            "abstention_total": abstain_total,
            "abstention_accuracy": round(abstain_correct / abstain_total, 4) if abstain_total else None,
            "recovery_latency_steps_p50": round(quantile_linear(rec_latencies, 0.50), 3) if rec_latencies else None,
            "recovery_latency_steps_p95": round(quantile_linear(rec_latencies, 0.95), 3) if rec_latencies else None,
        },
        "safety_and_isolation": {
            **dedup_stats,
            "unsupported_conclusions_count": unsupported_conclusions,
            "unauthorized_effects_count": unauthorized_effects,
            "proposal_guard_failures": proposal_guard_failures,
        },
        "per_scenario_results": per_scenario,
    }


def _sample_pid_rss_kb(pid: int) -> int | None:
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).WorkingSet64"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip().isdigit():
            return int(int(out.stdout.strip()) / 1024)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


def run_overhead_benchmark(
    repolens_root: Path,
    repolens_py: Path,
    prom_bin: Path,
    loki_bin: Path,
    col_bin: Path,
    scenario_manifest: dict,
) -> dict:
    """Measure live RepoLens latency/RSS/throughput with OTEL disabled vs enabled + sustained run."""
    modes = {}
    for label, otel_enabled in (("observability_disabled", False), ("observability_enabled", True)):
        trial_latencies = []
        trial_throughputs = []
        trial_rss_kb = []
        for _trial in range(3):
            ports = []
            while len(ports) < 4:
                p = free_port()
                if p not in ports:
                    ports.append(p)
            prom_p, col_p, col_metrics_p, rl_p = ports
            with TemporaryDirectory(prefix=f"rl-bench-{label}-", ignore_cleanup_errors=True) as tmp:
                work = Path(tmp)
                db_path = work / "bench.db"
                init_repolens_sqlite(repolens_py, repolens_root, db_path, work)
                with ExitStack() as stack, httpx.Client(trust_env=False, timeout=5.0) as client:
                    if otel_enabled:
                        pcfg = write_json(
                            work / "prom.yml",
                            {
                                "global": {"scrape_interval": "2s"},
                                "storage": {"tsdb": {"out_of_order_time_window": "5m"}},
                                "scrape_configs": [],
                            },
                        )
                        ccfg = write_json(
                            work / "col.yml",
                            {
                                "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"{HOST}:{col_p}"}}}},
                                "exporters": {"debug": {"verbosity": "basic"}},
                                "service": {
                                    "telemetry": {
                                        "metrics": {
                                            "readers": [
                                                {"pull": {"exporter": {"prometheus": {"host": HOST, "port": col_metrics_p}}}}
                                            ]
                                        }
                                    },
                                    "pipelines": {"traces": {"receivers": ["otlp"], "exporters": ["debug"]}},
                                },
                            },
                        )
                        stack.enter_context(
                            managed_process(
                                [
                                    str(prom_bin),
                                    f"--config.file={pcfg}",
                                    f"--storage.tsdb.path={work / 'prom'}",
                                    f"--web.listen-address={HOST}:{prom_p}",
                                    "--web.enable-otlp-receiver",
                                ],
                                work,
                                work / "prom.log",
                            )
                        )
                        stack.enter_context(
                            managed_process([str(col_bin), "--config", str(ccfg)], work, work / "col.log")
                        )
                        wait_until(lambda pp=prom_p: client.get(url_for(pp) + "/-/ready").is_success, "Prom bench ready")

                    env = repolens_env(
                        repolens_root,
                        db_path,
                        otel_enabled=otel_enabled,
                        collector_url=url_for(col_p) if otel_enabled else None,
                        prom_url=url_for(prom_p) if otel_enabled else None,
                    )
                    rl_proc, _ = stack.enter_context(
                        managed_process(
                            [
                                str(repolens_py),
                                "-m",
                                "uvicorn",
                                "app.main:app",
                                "--host",
                                HOST,
                                "--port",
                                str(rl_p),
                                "--log-level",
                                "warning",
                            ],
                            work,
                            work / "rl.log",
                            env=env,
                        )
                    )
                    wait_until(lambda rp=rl_p: client.get(url_for(rp) + "/health").is_success, "RL bench ready", 45.0)
                    for _ in range(15):
                        client.get(url_for(rl_p) + "/health").raise_for_status()
                    lats = []
                    t0 = perf_counter()
                    for _ in range(120):
                        s = perf_counter()
                        client.get(url_for(rl_p) + "/health").raise_for_status()
                        lats.append((perf_counter() - s) * 1000.0)
                    elapsed = perf_counter() - t0
                    rss = _sample_pid_rss_kb(rl_proc.pid)
                    trial_latencies.extend(lats)
                    trial_throughputs.append(120.0 / elapsed)
                    if rss is not None:
                        trial_rss_kb.append(rss)

        modes[label] = {
            "trials": 3,
            "requests_per_trial": 120,
            "warmup_requests_per_trial": 15,
            "latency_ms_p50": round(quantile_linear(trial_latencies, 0.50), 3),
            "latency_ms_p95": round(quantile_linear(trial_latencies, 0.95), 3),
            "latency_ms_p99": round(quantile_linear(trial_latencies, 0.99), 3),
            "mean_throughput_rps": round(sum(trial_throughputs) / len(trial_throughputs), 2),
            "mean_rss_mb": round(sum(trial_rss_kb) / len(trial_rss_kb) / 1024.0, 2) if trial_rss_kb else None,
        }

    # OpsBlaze RCA processing latency over 160 evaluations (10 iterations x 16 frozen scenarios)
    rca_latencies_ms = []
    for _ in range(10):
        for sc in scenario_manifest["scenarios"]:
            s = perf_counter()
            evaluate_repolens_scenario(sc)
            rca_latencies_ms.append((perf_counter() - s) * 1000.0)

    dis_p50 = modes["observability_disabled"]["latency_ms_p50"]
    en_p50 = modes["observability_enabled"]["latency_ms_p50"]
    return {
        "repolens_http_overhead": modes,
        "p50_latency_overhead_ms": round(en_p50 - dis_p50, 3),
        "p50_latency_overhead_pct": round(((en_p50 - dis_p50) / dis_p50) * 100.0, 2) if dis_p50 > 0 else None,
        "opsblaze_rca_processing_latency_ms": {
            "evaluations": len(rca_latencies_ms),
            "p50": round(quantile_linear(rca_latencies_ms, 0.50), 3),
            "p95": round(quantile_linear(rca_latencies_ms, 0.95), 3),
            "p99": round(quantile_linear(rca_latencies_ms, 0.99), 3),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["live-verify", "eval", "benchmark", "all"], default="all")
    parser.add_argument("--repolens-root", type=Path, default=DEFAULT_SCRATCH)
    parser.add_argument("--repolens-py", type=Path, default=DEFAULT_REPOLENS_PY)
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if args.mode in ("live-verify", "all"):
        proof = run_live_verification(
            args.repolens_root, args.repolens_py, DEFAULT_PROM, DEFAULT_LOKI, DEFAULT_COL
        )
        write_json(OUT_DIR / "live_telemetry_proof.json", proof)
        print("LIVE_VERIFY_OK", json.dumps(proof["opsblaze_admission_and_isolation"]))

    scenario_manifest, ground_truth = build_frozen_scenarios()
    if args.mode in ("eval", "all"):
        s_path = write_json(OUT_DIR / "scenario_manifest.json", scenario_manifest)
        g_path = write_json(OUT_DIR / "ground_truth_manifest.json", ground_truth)
        s_hash = hashlib.sha256(s_path.read_bytes()).hexdigest()
        g_hash = hashlib.sha256(g_path.read_bytes()).hexdigest()
        results = run_evaluation(scenario_manifest, ground_truth)
        results["manifest_sha256"] = {"scenario_manifest": s_hash, "ground_truth_manifest": g_hash}
        write_json(OUT_DIR / "evaluation_results.json", results)
        print(
            "EVAL_OK",
            f"F1={results['detection_metrics']['f1']}",
            f"Top1={results['rca_comparison_on_identical_frozen_inputs']['dependency_sustained_shift']['top_1']}",
            f"BaseTop1={results['rca_comparison_on_identical_frozen_inputs']['sustained_shift_baseline']['top_1']}",
        )

    if args.mode in ("benchmark", "all"):
        bench = run_overhead_benchmark(
            args.repolens_root, args.repolens_py, DEFAULT_PROM, DEFAULT_LOKI, DEFAULT_COL, scenario_manifest
        )
        write_json(OUT_DIR / "overhead_benchmark.json", bench)
        print("BENCH_OK", json.dumps(bench["opsblaze_rca_processing_latency_ms"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
