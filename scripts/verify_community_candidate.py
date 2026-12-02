"""Verify the installed Community artifact on a disposable loopback stack."""

import argparse
import asyncio
import json
import os
import platform
import re
import secrets
import socket
import subprocess
import sys
import tarfile
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from hashlib import file_digest
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.testing import WorkflowEnvironment

WORKLOAD_CONCURRENCY = 20
WORKLOAD_REFERENCE_WAVES = 50


def loopback_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def running_module(env: dict[str, str], module: str, *args: str):
    process = subprocess.Popen([sys.executable, "-m", module, *args], env=env)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=4)


async def check_disposable_database(url: str) -> str:
    parsed = make_url(url)
    if (
        parsed.drivername != "postgresql+asyncpg" or parsed.host != "127.0.0.1"
        or not re.fullmatch(r"opsblaze_candidate_[a-z0-9]+", parsed.database or "")
        or parsed.query
    ):
        raise ValueError("candidate verification requires a dedicated loopback PostgreSQL database")
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            if await conn.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public')")):
                raise ValueError("candidate database must start empty")
            return await conn.scalar(text("SHOW server_version"))
    finally:
        await engine.dispose()


async def wait_for(observe, accept, label: str, *,
                   processes: list[subprocess.Popen], timeout: float = 40):
    deadline = perf_counter() + timeout
    latest = None
    while perf_counter() < deadline:
        exits = [proc.poll() for proc in processes]
        if any(code is not None for code in exits):
            raise RuntimeError(f"a candidate process stopped during {label}: {exits}")
        try:
            latest = await observe()
        except httpx.ConnectError:
            pass
        else:
            if accept(latest):
                return latest
        await asyncio.sleep(0.15)
    observed = "unreachable"
    if latest is not None:
        observed = f"HTTP {latest.status_code}"
        if latest.status_code == 200:
            observed = latest.json().get("status_projection", observed)
    raise RuntimeError(f"candidate did not reach {label}: {observed}")


async def measure_restart(client, headers, env, target, stack, dispatcher, processes) -> dict:
    """Measure a bounded burst while dispatch is stopped and after a restart."""
    queue = "/v1/operations/queues"
    async def queues():
        response = await client.get(queue, headers=headers)
        response.raise_for_status()
        return response

    # The verified recovery leaves one experience projection for the separate projector.
    background_outbox = 1

    def burst_drained(response):
        snapshot = response.json()
        return snapshot["pending_outbox"] == background_outbox and snapshot["active_incidents"] == 0

    await wait_for(queues, burst_drained, "initial Temporal queue drain", processes=processes)
    dispatcher.terminate()
    await asyncio.to_thread(dispatcher.wait, 8)
    processes.remove(dispatcher)

    async def submit():
        started = perf_counter()
        result = await client.post("/v1/incidents", headers={**headers, "Idempotency-Key": uuid4().hex},
                                   json={"target_id": target})
        return result, (perf_counter() - started) * 1000

    burst = await asyncio.gather(*(submit() for _ in range(12)))
    admitted = [item.json()["id"] for item, _ in burst if item.status_code == 202]
    shed = sum(item.status_code == 429 for item, _ in burst)
    if len(admitted) != 4 or shed != 8:
        raise RuntimeError(f"admission ceiling violated: {len(admitted)} accepted, {shed} rejected with 429")
    snapshot = (await queues()).json()
    if snapshot["pending_outbox"] != background_outbox + len(admitted) or snapshot["active_incidents"] != len(admitted):
        raise RuntimeError("live queue depth does not match durable admissions")

    restarted_at = perf_counter()
    processes.append(stack.enter_context(running_module(env, "backend.workers.dispatcher")))

    async def finished(incident_id: str):
        await wait_for(
            lambda: client.get(f"/v1/incidents/{incident_id}", headers=headers),
            lambda r: r.status_code == 200 and r.json()["status_projection"] == "NEEDS_REVIEW",
            "healthy simulator handoff", processes=processes, timeout=30,
        )
        effects = (await client.get(f"/v1/incidents/{incident_id}/effects", headers=headers)).raise_for_status().json()
        if effects:
            raise RuntimeError("a healthy target investigation created an effect")

    await asyncio.gather(*(finished(incident_id) for incident_id in admitted))
    await wait_for(queues, burst_drained, "restarted Temporal queue drain",
                   processes=processes, timeout=30)
    drain_ms = round((perf_counter() - restarted_at) * 1000)
    probe, probe_ms = await submit()
    if probe.status_code != 202:
        raise RuntimeError("admission did not recover after queue drain")
    await finished(probe.json()["id"])
    times = sorted(elapsed for _, elapsed in burst)
    return {
        "scope": "LOOPBACK_SIMULATOR_BURST", "requests": len(burst), "tenant_active_cap": 4,
        "accepted_202": len(admitted), "shed_429": shed,
        "admission_p95_ms": round(times[ceil(0.95 * len(times)) - 1], 3),
        "background_experience_intents": background_outbox,
        "durable_backlog_before_restart": snapshot["pending_outbox"] - background_outbox,
        "restart_to_drained_ms": drain_ms, "post_drain_admitted": True,
        "post_drain_admission_ms": round(probe_ms, 3),
        "unexpected_effects": 0,
    }


def application_rss_bytes(processes) -> int:
    pids = [process.pid for process in processes]
    if sys.platform == "win32":
        # A Windows virtual environment can start each server through a launcher.
        pid_list = ",".join(str(pid) for pid in pids)
        script = (
            f"$roots = @({pid_list}); "
            "$children = Get-CimInstance Win32_Process | "
            "Where-Object { $_.ParentProcessId -in $roots }; "
            "($roots + @($children.ProcessId)) | Sort-Object -Unique | ForEach-Object { "
            "(Get-Process -Id $_ -ErrorAction Stop).WorkingSet64 }"
        )
        observed = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            text=True, timeout=15,
        )
        return sum(int(line) for line in observed.splitlines())
    page_size = os.sysconf("SC_PAGE_SIZE")
    return sum(int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * page_size for pid in pids)


async def measure_native_workload(client, headers, url, target, processes, workflow_client, waves: int) -> dict:
    """Measure a fixed closed-loop workload after one verified simulator recovery."""
    engine = create_async_engine(url)

    async def database_metrics() -> tuple[int, int]:
        async with engine.connect() as connection:
            size = await connection.scalar(text("SELECT pg_database_size(current_database())"))
            effects = await connection.scalar(text("SELECT count(*) FROM effect_receipt"))
            return size, effects

    async def require_drain(*, completed: bool):
        await wait_for(
            lambda: client.get("/v1/operations/queues", headers=headers),
            lambda r: r.status_code == 200 and r.json()["pending_outbox"] == 1
            and (not completed or r.json()["active_incidents"] == 0),
            "native workload drain", processes=processes,
        )

    async def admit_and_snapshot() -> tuple[str, float, float]:
        started = perf_counter()
        admitted = await client.post("/v1/incidents", json={"target_id": target},
                                     headers={**headers, "Idempotency-Key": uuid4().hex})
        admission_ms = (perf_counter() - started) * 1000
        if admitted.status_code != 202:
            raise RuntimeError(f"reference workload admission returned HTTP {admitted.status_code}")
        incident_id = admitted.json()["id"]
        path = f"/v1/incidents/{incident_id}"
        started = perf_counter()
        snapshot = await client.get(path, headers=headers)
        snapshot_ms = (perf_counter() - started) * 1000
        if snapshot.status_code != 200 or snapshot.json()["id"] != incident_id:
            raise RuntimeError(f"reference workload snapshot failed with HTTP {snapshot.status_code}")
        return incident_id, admission_ms, snapshot_ms

    async def require_handoff(incident_id: str):
        handle = workflow_client.get_workflow_handle(f"opsblaze/{headers['X-Tenant-Id']}/{incident_id}")
        # Reach durable completion without adding a tight HTTP polling workload.
        if await asyncio.wait_for(handle.result(), timeout=45) != "NEEDS_REVIEW":
            raise RuntimeError("reference healthy-target investigation did not hand off")
        completed = (await client.get(f"/v1/incidents/{incident_id}", headers=headers)).raise_for_status().json()
        if completed["status_projection"] != "NEEDS_REVIEW":
            raise RuntimeError("reference healthy-target handoff was not projected")

    try:
        await require_drain(completed=True)
        before_size, before_effects = await database_metrics()
        rss = [await asyncio.to_thread(application_rss_bytes, processes)]
        started = perf_counter()
        results = []
        for wave in range(waves):
            batch = await asyncio.gather(*(admit_and_snapshot() for _ in range(WORKLOAD_CONCURRENCY)))
            await require_drain(completed=False)
            await asyncio.gather(*(require_handoff(incident_id) for incident_id, _, _ in batch))
            results.extend(batch)
            if (wave + 1) % 10 == 0:
                rss.append(await asyncio.to_thread(application_rss_bytes, processes))
        await require_drain(completed=True)
        elapsed_seconds = perf_counter() - started
        rss.append(await asyncio.to_thread(application_rss_bytes, processes))
        after_size, after_effects = await database_metrics()
        if len({item[0] for item in results}) != len(results) or after_effects != before_effects:
            raise RuntimeError("reference workload produced duplicates or unexpected effects")
    finally:
        await engine.dispose()

    count = len(results)
    admission = sorted(item[1] for item in results)
    snapshots = sorted(item[2] for item in results)
    return {
        "scope": "SINGLE_HOST_HEALTHY_SIMULATOR", "waves": waves, "concurrent_investigations": WORKLOAD_CONCURRENCY,
        "incidents": count, "elapsed_seconds": round(elapsed_seconds, 3),
        "incidents_per_minute": round(count * 60 / elapsed_seconds, 3),
        "admission_p95_ms": round(admission[ceil(0.95 * count) - 1], 3),
        "snapshot_p95_ms": round(snapshots[ceil(0.95 * count) - 1], 3),
        "processor": platform.processor() or platform.machine(), "logical_processors": os.cpu_count(),
        "application_resident_bytes_start": rss[0], "application_resident_bytes_end": rss[-1],
        "application_resident_bytes_peak_sample": max(rss), "database_bytes_growth": after_size - before_size,
        "unexpected_effects": 0,
    }


async def verify(args):
    if not __debug__:
        raise RuntimeError("candidate verification requires Python assertions")
    source = Path("SOURCE_COMMIT").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{40}", source) or source != args.source_commit:
        raise ValueError("archive SOURCE_COMMIT does not match the candidate")
    with args.archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as archive:
            markers = [member for member in archive if member.name in ("SOURCE_COMMIT", "./SOURCE_COMMIT")]
            expected = f"{source}\n".encode("ascii")
            if len(markers) != 1 or not markers[0].isfile() or markers[0].size != len(expected):
                raise ValueError("archive lacks an unambiguous source marker")
            with archive.extractfile(markers[0]) as marker:
                if marker.read() != expected:
                    raise ValueError("archive source marker differs from the extracted source")
    postgres = await check_disposable_database(os.environ["OPSBLAZE_DATABASE_URL"])
    tenant = "release-lab"
    target = "candidate-simulator"
    api_port = loopback_port()
    temporal_port = loopback_port()
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("OPSBLAZE_") and key != "PYTHONPATH"}
    env.update(
        OPSBLAZE_ENVIRONMENT="development",
        OPSBLAZE_DATABASE_URL=os.environ["OPSBLAZE_DATABASE_URL"],
        OPSBLAZE_TEMPORAL_ADDRESS=f"127.0.0.1:{temporal_port}",
        OPSBLAZE_LOCAL_TOKEN=secrets.token_hex(24),
        OPSBLAZE_REVIEW_TOKEN=secrets.token_hex(24),
    )
    if args.measure_restart:
        env["OPSBLAZE_MAX_ACTIVE_INCIDENTS_PER_TENANT"] = "4"
    if args.workload_waves:
        env["OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE"] = str(WORKLOAD_REFERENCE_WAVES * WORKLOAD_CONCURRENCY + 1)
    started = perf_counter()
    for command in (["alembic", "upgrade", "head"], ["alembic", "check"],
                    ["backend.workers.seed_simulator", "--tenant", tenant, "--target", target],
                    ["backend.adapters.conformance"]):
        subprocess.run([sys.executable, "-m", *command], env=env, check=True, timeout=90)
    print("Migrations, simulator seed and adapter qualification passed", flush=True)
    async with await WorkflowEnvironment.start_local(
        port=temporal_port,
        dev_server_existing_path=args.temporal_cli,
        dev_server_startup_timeout=timedelta(seconds=45),
        dev_server_database_filename=str(args.temporal_store),
    ) as temporal:
        with ExitStack() as stack:
            processes = [
                stack.enter_context(running_module(env, module, *arguments))
                for module, arguments in (
                    ("backend.community", ("--port", str(api_port))),
                    ("backend.workers.dispatcher", ()),
                    ("backend.workers.incident_worker", ()),
                )
            ]
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{api_port}", timeout=3) as client:
                await wait_for(lambda: client.get("/healthz"), lambda r: r.status_code == 200,
                               "API liveness", processes=processes)
                (await client.get("/v1/health/ready")).raise_for_status()
                assert (await client.get("/release-profile")).json()["effect_scope"] == "simulator_only"
                index = (await client.get("/")).raise_for_status()
                assert "OpsBlaze" in index.text and "frame-ancestors 'none'" in index.headers["content-security-policy"]
                assert (await client.get("/v1/incidents")).status_code == 422
                headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": env["OPSBLAZE_LOCAL_TOKEN"]}
                created = await client.post(
                    "/v1/incidents", headers={**headers, "Idempotency-Key": uuid4().hex},
                    json={"target_id": target},
                )
                assert created.status_code == 202
                incident_id = created.json()["id"]
                path = "/v1/incidents/" + incident_id
                for state in ("AWAITING_APPROVAL", "VERIFIED"):
                    await wait_for(
                        lambda: client.get(path, headers=headers),
                        lambda r, expected=state: r.status_code == 200 and r.json()["status_projection"] == expected,
                        state, processes=processes,
                    )
                    if state == "AWAITING_APPROVAL":
                        plan, = (await client.get(path + "/plans", headers=headers)).raise_for_status().json()
                        review_path = f"/v1/plans/{plan['id']}/decisions"
                        request = {"decision": "APPROVE"}
                        review = {**headers, "If-Match": str(plan["version"])}
                        assert (await client.post(review_path, headers=review, json=request)).status_code == 403
                        review["X-OpsBlaze-Reviewer-Token"] = env["OPSBLAZE_REVIEW_TOKEN"]
                        assert (await client.post(review_path, headers=review, json=request)).status_code == 201
                effect, = (await client.get(path + "/effects", headers=headers)).raise_for_status().json()
                assert effect["state"] == "VERIFIED"
                observed = (await client.get(f"/v1/targets/{target}/simulator", headers=headers)).raise_for_status().json()
                assert observed["healthy"] is True and observed["version"] == 2
                handle = temporal.client.get_workflow_handle(f"opsblaze/{tenant}/{incident_id}")
                assert await asyncio.wait_for(handle.result(), timeout=15) == "VERIFIED"
                capacity = await measure_restart(client, headers, env, target, stack, processes[1], processes) if args.measure_restart else None
                workload = await measure_native_workload(
                    client, headers, env["OPSBLAZE_DATABASE_URL"], target, processes, temporal.client, args.workload_waves,
                ) if args.workload_waves else None
    print("Readiness, anonymous refusal, separate reviewer and simulator recovery passed", flush=True)
    args.output.write_text(json.dumps({
        "source_commit": source, "artifact_sha256": digest, "result": "PASS",
        "platform": platform.platform(), "python": platform.python_version(),
        "postgresql": postgres, "elapsed_seconds": round(perf_counter() - started, 3),
        "bounded_restart_profile": capacity,
        "single_host_workload": workload,
        "checks": ["migrations", "schema_drift", "simulator_conformance", "liveness", "readiness", "built_ui",
                   "anonymous_refusal", "reviewer_separation", "durable_simulator_recovery", "verified_postcondition"],
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--temporal-cli")
    measurement = parser.add_mutually_exclusive_group()
    measurement.add_argument("--measure-restart", action="store_true", help="measure simulator burst and dispatcher drain")
    measurement.add_argument("--workload-waves", type=int, choices=range(1, WORKLOAD_REFERENCE_WAVES + 1),
                             help="measure waves of 20 simulator investigations; use 50 for the 1,000-incident profile")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="opsblaze-candidate-temporal-") as directory:
        args.temporal_store = Path(directory) / "temporal.db"
        asyncio.run(verify(args))
