"""Owner-controlled NumPy HTTP workload + genuine OpsBlaze collector and read fixture.
No repository code, production effects, native PostgreSQL claims, or external targets.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

import httpx
import numpy as np
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output-dir", type=Path, required=True)
parser.add_argument(
    "--serve",
    action="store_true",
    help="Expose a disposable loopback UI fixture until stdin closes",
)
args = parser.parse_args()
OUT = args.output_dir.resolve()
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT))
TOKEN = secrets.token_hex(24)
REVIEW = secrets.token_hex(24)
TENANT = "numpy-lab"
SOURCE = "numpy-local"
TARGET = "numpy-local-service"
N = 28
THRESHOLD = 30.0
state = {"delay": 0.0, "metrics": {}}
matrix = np.arange(4096, dtype=np.int64).reshape(64, 64)
diagonal = np.arange(1, 65, dtype=np.int64)
right = np.diag(diagonal)
expected = sum(
    int(matrix[i, j]) * int(diagonal[j]) for i in range(64) for j in range(64)
)
queries = {
    "p50_ms": "numpy_latency_p50_ms",
    "p95_ms": "numpy_latency_p95_ms",
    "p99_ms": "numpy_latency_p99_ms",
    "error_ratio_1h": "numpy_observed_error_fraction",
    "requests_per_second": "numpy_workload_requests_per_second",
}


class Service(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, data, code=200):
        body = json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        req = urlsplit(self.path)
        if req.path == "/work":
            if state["delay"]:
                time.sleep(state["delay"])
            output = matrix @ right
            good = (
                bool(np.array_equal(output, matrix * diagonal))
                and int(output.sum()) == expected
            )
            self.send_json(
                {"checksum": int(output.sum()), "correct": good}, 200 if good else 500
            )
        elif req.path == "/api/v1/alerts":
            self.send_json({"status": "success", "data": {"alerts": []}})
        elif req.path == "/api/v1/query":
            q = parse_qs(req.query)
            key = q.get("query", [""])[0]
            value = state["metrics"].get(key)
            stamp = float(q["time"][0])
            self.send_json(
                {
                    "status": "success",
                    "data": {
                        "resultType": "vector",
                        "result": []
                        if value is None
                        else [{"value": [stamp, str(value)]}],
                    },
                }
            )
        else:
            self.send_error(404)


async def main():
    with (
        TemporaryDirectory() as temp,
        socket.socket() as sock,
        ThreadingHTTPServer(("127.0.0.1", 0), Service) as work,
    ):
        os.environ.pop("OPSBLAZE_CREDENTIALS_FILE", None)
        os.environ.update(
            OPSBLAZE_DATABASE_URL=f"sqlite+aiosqlite:///{Path(temp).as_posix()}/checks.db",
            OPSBLAZE_ENVIRONMENT="development",
            OPSBLAZE_AI_ADVISORY_ENABLED="false",
            OPSBLAZE_LOCAL_TOKEN=TOKEN,
            OPSBLAZE_REVIEW_TOKEN=REVIEW,
        )
        from httpx import ASGITransport, AsyncClient

        from backend.alert_triage import aggregate, metric_context, reference_decision
        from backend.community import workbench_application
        from backend.database import get_engine, get_session_maker
        from backend.investigator.baseline import inspect
        from backend.models import (
            Base,
            MonitoringObservation,
            MonitoringSource,
            SimulatorTarget,
        )
        from backend.monitoring_binding import config_pin
        from backend.monitoring_projection import project, snapshot_digest
        from backend.monitoring_store import latest_summary, summary_history
        from backend.operational_review import collect_evidence, validate_config
        from backend.schemas import IncidentCreate
        from backend.services import admit_incident

        thread = threading.Thread(target=work.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{work.server_port}"
        config = validate_config(
            {
                "source_id": SOURCE,
                "base_url": base,
                "services": {
                    "numpy-matrix": {
                        "latency": {
                            "query": queries["p95_ms"],
                            "threshold": THRESHOLD,
                            "direction": "above",
                        }
                    }
                },
                "dashboard": {"numpy-matrix": {"region": "Other", "queries": queries}},
            }
        )
        pin = config_pin(config)
        engine = get_engine()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = get_session_maker()
        async with sessions.begin() as db:
            db.add(
                MonitoringSource(
                    tenant_id=TENANT, source_id=SOURCE, config_sha256=pin, enabled=True
                )
            )
            db.add(
                SimulatorTarget(
                    tenant_id=TENANT, target_id=TARGET, healthy=False, version=1
                )
            )
        async with sessions() as db:
            incident = await admit_incident(
                db, TENANT, "numpy-workload-case", IncidentCreate(target_id=TARGET)
            )
        await inspect(sessions, TENANT, incident.id, allow_memory=False)
        measures = []
        total_ok = 0
        total_n = 0
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            for name, added, expected_decision in [
                ("baseline", 0.0, "NO_ACTIVE_ALERTS"),
                ("injected_delay", 0.08, "REVIEW_METRICS"),
                ("delay_removed", 0.0, "NO_ACTIVE_ALERTS"),
            ]:
                state["delay"] = added
                times = []
                ok = 0
                started = time.perf_counter_ns()
                for _ in range(N):
                    tick = time.perf_counter_ns()
                    res = client.get(base + "/work")
                    elapsed = (time.perf_counter_ns() - tick) / 1e6
                    times.append(elapsed)
                    body = res.json()
                    if (
                        res.status_code == 200
                        and body["correct"]
                        and body["checksum"] == expected
                    ):
                        ok += 1
                duration = (time.perf_counter_ns() - started) / 1e9
                total_ok += ok
                total_n += N
                vals = np.percentile(times, [50, 95, 99])
                metrics = {
                    queries["p50_ms"]: float(vals[0]),
                    queries["p95_ms"]: float(vals[1]),
                    queries["p99_ms"]: float(vals[2]),
                    queries["error_ratio_1h"]: float((total_n - total_ok) / total_n),
                    queries["requests_per_second"]: N / duration,
                }
                state["metrics"] = metrics
                obs = await collect_evidence(config, allow_loopback_http=True)
                digest = snapshot_digest(obs)
                decision = reference_decision(aggregate(obs), metric_context(obs))
                cycle = {
                    "scope": "READ_ONLY_MONITORING_CYCLE",
                    "source_id": SOURCE,
                    "snapshot_sha256": digest,
                    "telemetry_complete": True,
                    "promotion_eligible": False,
                    "triage": {
                        "scope": "LOCAL_RULE_TRIAGE",
                        "status": "COMPLETED",
                        "decision": decision,
                        "snapshot_sha256": digest,
                    },
                }
                observed, summary = project(obs, cycle)
                assert ok == N, (name, ok, N)
                measured_decision = (
                    "REVIEW_METRICS"
                    if metrics[queries["p95_ms"]] > THRESHOLD
                    else "NO_ACTIVE_ALERTS"
                )
                assert decision == measured_decision, (name, decision, metrics)
                phase_expectation_met = decision == expected_decision
                assert (
                    summary.dashboard is not None
                    and summary.dashboard[0].p95_ms == metrics[queries["p95_ms"]]
                )
                # Seed only the disposable SQLite *read* fixture with the real validated
                # projected observation. Native ingestion still requires PostgreSQL and
                # is NOT invoked or claimed by this script.
                async with sessions.begin() as db:
                    db.add(
                        MonitoringObservation(
                            tenant_id=TENANT,
                            source_id=SOURCE,
                            snapshot_sha256=digest,
                            observed_at=observed,
                            summary=summary.model_dump(),
                            config_sha256=pin,
                        )
                    )
                measures.append(
                    {
                        "stage": name,
                        "samples": N,
                        "correct_results": ok,
                        "injected_delay_ms": added * 1000,
                        "p50_ms": metrics[queries["p50_ms"]],
                        "p95_ms": metrics[queries["p95_ms"]],
                        "p99_ms": metrics[queries["p99_ms"]],
                        "requests_per_second": metrics[queries["requests_per_second"]],
                        "decision": decision,
                        "phase_expectation_met": phase_expectation_met,
                        "snapshot_sha256": digest,
                    }
                )
        async with sessions() as db:
            latest = await latest_summary(db, TENANT, SOURCE)
            history = await summary_history(db, TENANT, SOURCE, "1h")
            assert latest and len(history.observations) == 3
        app = workbench_application(ROOT / "frontend/dist")
        hdr = {"X-Tenant-Id": TENANT, "X-OpsBlaze-Token": TOKEN}
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://local-api"
        ) as client:
            latestres = await client.get(
                "/v1/monitoring/latest", params={"source_id": SOURCE}, headers=hdr
            )
            histres = await client.get(
                "/v1/monitoring/history",
                params={"source_id": SOURCE, "window": "1h"},
                headers=hdr,
            )
            assert latestres.status_code == 200 and histres.status_code == 200, (
                latestres.status_code,
                histres.status_code,
            )
            assert (
                len(histres.json()["observations"]) == 3
                and latestres.json()["snapshot_sha256"]
                == measures[-1]["snapshot_sha256"]
            )
            receipt = {
                "numpy_version": np.__version__,
                "repo": "https://github.com/numpy/numpy",
                "release_tag": "v2.5.5" if np.__version__ == "2.5.5" else None,
                "release_commit": "afcbc6d21a88a7b59c5bfe115198e24ed51b3dae"
                if np.__version__ == "2.5.5"
                else None,
                "case_scope": "owner-controlled loopback numerical service; validated collector and read-only SQLite fixture, not native PostgreSQL ingest or production recovery",
                "known_threshold_ms": THRESHOLD,
                "expected_checksum": expected,
                "measurements": measures,
                "all_predeclared_phase_expectations_met": all(
                    row["phase_expectation_met"] for row in measures
                ),
                "total_correct": total_ok,
                "total_requests": total_n,
                "api_latest_status": latestres.status_code,
                "api_history_count": len(histres.json()["observations"]),
                "api_observed_at": latestres.json()["observed_at"],
                "promotion_eligible": latestres.json()["summary"]["promotion_eligible"],
            }
        (OUT / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt), flush=True)
        if not args.serve:
            await engine.dispose()
            work.shutdown()
            thread.join(timeout=5)
            if not receipt["all_predeclared_phase_expectations_met"]:
                raise SystemExit(
                    "Workload contrast did not meet all predeclared phase expectations; inspect the measured receipt"
                )
            return
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        fd = os.open(
            OUT / "connection.json", os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600
        )
        with os.fdopen(fd, "w") as f:
            json.dump(
                {
                    "origin": f"http://127.0.0.1:{port}",
                    "tenant": TENANT,
                    "source": SOURCE,
                    "token": TOKEN,
                    "reviewer": REVIEW,
                    "incident": str(incident.id),
                },
                f,
            )
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", proxy_headers=False)
        )

        def disconnect():
            sys.stdin.buffer.read(1)
            server.should_exit = True

        threading.Thread(target=disconnect, daemon=True).start()
        try:
            await server.serve(sockets=[sock])
        finally:
            await engine.dispose()
            work.shutdown()
            thread.join(timeout=5)


if __name__ == "__main__":
    asyncio.run(main())
