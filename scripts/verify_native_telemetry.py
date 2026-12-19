"""Qualify loopback-only telemetry against an explicitly disposable PostgreSQL database."""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic, perf_counter, process_time, sleep, time_ns
from uuid import uuid4

import httpx
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.models import MonitoringSource
from backend.monitoring_binding import config_pin
from backend.operational_review import validate_config

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def allocate_ports(count: int) -> tuple[int, ...]:
    """Reserve the whole set together so the OS cannot recycle an earlier port."""
    with ExitStack() as reservations:
        selected = []
        for _ in range(count):
            probe = reservations.enter_context(socket.socket())
            probe.bind((HOST, 0))
            selected.append(probe.getsockname()[1])
        return tuple(selected)


def url(number):
    return f"http://{HOST}:{number}"


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


@contextmanager
def process(arguments, work, label, env=None):
    log = work / f"{label}.log"
    with log.open("wb") as output:
        child = subprocess.Popen(arguments, cwd=work, stdout=output, stderr=subprocess.STDOUT, env=env,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            yield log
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def wait_until(check, description, seconds=30):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except httpx.HTTPError:
            pass
        sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {description}")


@contextmanager
def instrumented_service():
    measurements = []
    lock = Lock()
    service_started, cpu_started = perf_counter(), process_time()

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            if self.path == "/metrics":
                with lock:
                    samples = sorted(duration for duration, _ in measurements)
                    requests = len(samples)
                    failures = sum(failed for _, failed in measurements)
                cpu_ratio = min((process_time() - cpu_started) / max(perf_counter() - service_started, 1e-6), 1)
                fields = {"lab_requests_total": requests, "lab_errors_total": failures, "lab_cpu_ratio": cpu_ratio}
                for name, percentile in (("p50", 0.50), ("p95", 0.95), ("p99", 0.99)):
                    if samples:
                        fields[f"lab_latency_{name}_ms"] = samples[int(percentile * (requests - 1))]
                data = "".join(f"{name} {value}\n" for name, value in fields.items()).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.end_headers()
                self.wfile.write(data)
                return
            started = perf_counter()
            sleep(0.005)
            failed = self.path == "/fail"
            self.send_response(503 if failed else 200)
            with lock:
                measurements.append(((perf_counter() - started) * 1000, failed))
            self.end_headers()

    with ThreadingHTTPServer((HOST, 0), Service) as service:
        thread = Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield service.server_port
        finally:
            service.shutdown()
            thread.join(timeout=5)


async def configure_source(database, tenant, config, *, enabled=True):
    engine = create_async_engine(database, hide_parameters=True)
    try:
        async with async_sessionmaker(engine).begin() as session:
            source = await session.get(MonitoringSource, config["source_id"])
            if source is None:
                session.add(MonitoringSource(source_id=config["source_id"], tenant_id=tenant,
                                             config_sha256=config_pin(config), enabled=enabled))
            else:
                assert (source.tenant_id, source.config_sha256) == (tenant, config_pin(config))
                source.enabled = enabled
    finally:
        await engine.dispose()


def run(args, work):
    database = os.environ["OPSBLAZE_DATABASE_URL"]
    target = make_url(database)
    if target.drivername != "postgresql+asyncpg" or target.host != HOST:
        raise ValueError("Expected an explicitly disposable database on IPv4 loopback")
    tenant = "native-telemetry-" + uuid4().hex[:12]
    credential = uuid4().hex + uuid4().hex
    source = tenant
    headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": credential}
    with httpx.Client(trust_env=False, timeout=6) as client, ExitStack() as stack:
        instrument = stack.enter_context(instrumented_service())
        prometheus, loki, grpc, collector, collector_metrics, api = allocate_ports(6)
        env = {key: value for key, value in os.environ.items() if key not in {
            "OPSBLAZE_CREDENTIALS_FILE", "OPSBLAZE_PROMETHEUS_TOKEN", "OPSBLAZE_LOKI_TOKEN", "OPENAI_API_KEY"}}
        env.update(OPSBLAZE_DATABASE_URL=database, OPSBLAZE_ENVIRONMENT="development", OPSBLAZE_LOCAL_TOKEN=credential,
                   OPSBLAZE_AI_ADVISORY_ENABLED="false", OPSBLAZE_OTEL_SAMPLE_RATIO="1",
                   OPSBLAZE_OTEL_TRACES_ENDPOINT=url(collector) + "/v1/traces", PYTHONPATH=str(ROOT))
        rules = write_json(work / "rules.yml", {"groups": [{"name": "native-fixture", "rules": [
            {"alert": "LabIncident", "expr": "lab_errors_total > 0", "labels": {"service": "fixture"}},
            {"alert": "LabUnmatched", "expr": "lab_errors_total > 0", "labels": {"service": "unbound"}},
        ]}]})
        prom_config = write_json(work / "prometheus.yml", {
            "global": {"scrape_interval": "1s", "evaluation_interval": "1s"}, "rule_files": [rules.name],
            "scrape_configs": [{"job_name": "instrumented-lab", "static_configs": [{"targets": [f"{HOST}:{instrument}"]}]}],
        })
        loki_config = write_json(work / "loki.yml", {
            "auth_enabled": True, "server": {"http_listen_address": HOST, "http_listen_port": loki,
                                                "grpc_listen_address": HOST, "grpc_listen_port": grpc},
            "common": {"instance_addr": HOST, "path_prefix": (work / "loki").as_posix(),
                       "storage": {"filesystem": {"chunks_directory": (work / "chunks").as_posix(),
                                                  "rules_directory": (work / "rules").as_posix()}},
                       "replication_factor": 1, "ring": {"kvstore": {"store": "inmemory"}}},
            "schema_config": {"configs": [{"from": "2024-01-01", "store": "tsdb", "object_store": "filesystem",
                                            "schema": "v13", "index": {"prefix": "lab_index_", "period": "24h"}}]},
            "analytics": {"reporting_enabled": False},
        })
        collector_config = write_json(work / "collector.yml", {
            "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"{HOST}:{collector}"}}}},
            "exporters": {"debug": {"verbosity": "detailed"}},
            "service": {"telemetry": {"metrics": {"readers": [{"pull": {"exporter": {
                "prometheus": {"host": HOST, "port": collector_metrics}}}}]}},
                "pipelines": {"traces": {"receivers": ["otlp"], "exporters": ["debug"]}}},
        })
        stack.enter_context(process([args.prometheus, f"--config.file={prom_config}", f"--storage.tsdb.path={work / 'prometheus'}",
                                     f"--web.listen-address={HOST}:{prometheus}"], work, "prometheus"))
        loki_args = [args.loki, f"-config.file={loki_config}"]
        current_loki = stack.enter_context(ExitStack())
        current_loki.enter_context(process(loki_args, work, "loki"))
        otlp_log = stack.enter_context(process([args.collector, "--config", collector_config], work, "otel-collector"))
        stack.enter_context(process([sys.executable, "-m", "backend.community", "--frontend-dir", ROOT / "frontend/dist",
                                     "--port", str(api)], work, "opsblaze", env))
        wait_until(lambda: client.get(url(api) + "/release-profile").is_success, "OpsBlaze")
        wait_until(lambda: client.get(url(loki) + "/ready").is_success, "Loki readiness", 60)
        wait_until(lambda: client.get(url(collector_metrics) + "/metrics").is_success, "Collector readiness")

        def prometheus_query(query):
            return client.get(url(prometheus) + "/api/v1/query", params={"query": query}).raise_for_status().json()["data"]["result"]

        wait_until(lambda: prometheus_query("lab_requests_total"), "initial instrumented service scrape")
        assert client.get(url(instrument) + "/work").status_code == 200
        assert client.get(url(instrument) + "/fail").status_code == 503
        log_scope = {"X-Scope-OrgID": tenant}
        log_query = 'sum(count_over_time({service="fixture"} |= "request failure" [10m]))'
        client.post(url(loki) + "/loki/api/v1/push", headers=log_scope, json={"streams": [
            {"stream": {"service": "fixture"}, "values": [[str(time_ns()), "request failure"]]},
        ]}).raise_for_status()
        wait_until(lambda: client.get(url(loki) + "/loki/api/v1/query", headers=log_scope,
                                     params={"query": log_query}).raise_for_status().json()["data"]["result"], "native LogQL result")
        wait_until(lambda: prometheus_query("ALERTS{alertstate='firing'}"), "native firing alerts")

        def threshold(query, value):
            return {"query": query, "threshold": value, "direction": "above"}

        def ratio(window):
            return f"rate(lab_errors_total[{window}]) / rate(lab_requests_total[{window}])"

        config = validate_config({"source_id": source, "base_url": url(prometheus),
            "loki": {"base_url": url(loki), "tenant_id": tenant},
            "services": {"fixture": {"latency": threshold("lab_latency_p95_ms", 200), "loki_errors": threshold(log_query, 0)}},
            "slos": {"fixture": {"objective": .99, "queries": {window: ratio(window) for window in ("5m", "1h", "30m", "6h")}}},
            "dashboard": {"fixture": {"region": "Other", "queries": {
                **{f"{name}_ms": f"lab_latency_{name}_ms" for name in ("p50", "p95", "p99")},
                "error_ratio_1h": ratio("1h"), "requests_per_second": "rate(lab_requests_total[1m])",
                "saturation_ratio": "lab_cpu_ratio",
            }}},
        })
        config_file = write_json(work / "monitor.json", config)
        asyncio.run(configure_source(database, tenant, config))

        def collect(label, expected):
            report = work / f"{label}.json"
            result = subprocess.run([sys.executable, "-m", "backend.monitoring_pipeline", "--config", config_file,
                "--journal", work / "native-observations.db", "--output", report,
                "--postgres-tenant", tenant, "--allow-loopback-http"], cwd=work, env=env, timeout=108,
                capture_output=True, text=True)
            assert result.returncode == expected, f"Monitoring cycle {label} exited {result.returncode}: {result.stderr}"
            return json.loads(report.read_text(encoding="utf-8"))

        first = collect("initial", 0)
        assert first["postgres_persisted"] and first["promotion_eligible"] is False
        selection = {"source_id": source}
        latest = url(api) + "/v1/monitoring/latest"
        report = client.get(latest, params=selection, headers=headers).raise_for_status().json()
        assert report["snapshot_sha256"] == first["snapshot_sha256"]
        summary = report["summary"]
        slot = summary["dashboard"][0]
        assert summary["firing"] == 2 and summary["unmatched"] == 1 and summary["breached"] >= 1
        assert 0 < slot["p50_ms"] <= slot["p95_ms"] <= slot["p99_ms"]
        assert slot["requests_per_second"] >= 0 and 0 <= slot["saturation_ratio"] <= 1
        assert slot["error_ratio_1h"] == .5 and slot["slo_state"] == "BREACHED"

        current_loki.close()
        degraded = collect("loki-unavailable", 2)
        assert degraded["telemetry_complete"] is False
        current_loki.enter_context(process(loki_args, work, "loki-restart"))
        wait_until(lambda: client.get(url(loki) + "/ready").is_success, "Loki restart", 60)
        client.post(url(loki) + "/loki/api/v1/push", headers=log_scope, json={"streams": [
            {"stream": {"service": "fixture"}, "values": [[str(time_ns()), "request failure after restart"]]},
        ]}).raise_for_status()
        recovered = collect("loki-restored", 0)
        history = client.get(url(api) + "/v1/monitoring/history", params=selection, headers=headers).raise_for_status().json()
        assert [row["snapshot_sha256"] for row in history["observations"]] == [
            item["snapshot_sha256"] for item in (first, degraded, recovered)]
        assert [row["summary"]["telemetry_complete"] for row in history["observations"]] == [True, False, True]
        assert log_query not in json.dumps(history) and "request failure" not in json.dumps(history)
        assert client.get(latest, params=selection, headers={**headers, "X-Tenant-Id": tenant + "-other"}).status_code == 404

        admission = client.post(url(api) + "/v1/incidents", headers={**headers, "Idempotency-Key": str(uuid4())},
                                json={"target_id": "native-trace-fixture"}).raise_for_status().json()
        graph = client.get(url(api) + f"/v1/incidents/{admission['id']}/lineage", headers=headers).raise_for_status().json()
        trace_ref, = graph["trace_refs"]
        def collector_received():
            log = otlp_log.read_text(encoding="utf-8", errors="replace")
            return any(all(value in span for value in (trace_ref["trace_id"], trace_ref["span_id"], "opsblaze.incident.admit"))
                       for span in log.split("ScopeSpans #") if "Span #" in span)

        wait_until(collector_received, "independent Collector trace receipt")
        assert trace_ref["collector_verified"] is False  # Receipt here is qualification evidence, not an API authority.
        if args.browser:
            browser_env = {**env, "OPSBLAZE_BROWSER_ORIGIN": url(api), "OPSBLAZE_BROWSER_TENANT": tenant,
                           "OPSBLAZE_BROWSER_SOURCE": source,
                           "OPSBLAZE_BROWSER_EVIDENCE": str(args.output.parent)}
            subprocess.run(["node", ROOT / "frontend/tests/native-telemetry.mjs"], env=browser_env, check=True, timeout=90)
        asyncio.run(configure_source(database, tenant, config, enabled=False))
        assert client.get(latest, params=selection, headers=headers).status_code == 404
        return {"observations": len(history["observations"]), "observed": summary, "loki_failure_and_recovery": True,
                "tenant_isolation": True, "disabled_source_denied": True, "collector_receipt": True, "browser": args.browser}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prometheus", "loki", "collector", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--disposable-postgres", action="store_true", required=True)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    for name in ("prometheus", "loki", "collector", "output"):
        setattr(args, name, getattr(args, name).resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="opsblaze-native-telemetry-") as directory:
        work = Path(directory)
        try:
            report = run(args, work)
        except Exception:
            for log in work.glob("*.log"):
                # Keep logs private to the disposable local run for diagnosis.
                (args.output.parent / log.name).write_bytes(log.read_bytes())
            raise
    write_json(args.output, report)
    print("Native Prometheus, Loki, PostgreSQL, OpsBlaze and Collector checks passed")


if __name__ == "__main__":
    main()
