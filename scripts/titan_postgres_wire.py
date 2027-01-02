"""Controlled disposable native PostgreSQL and loopback workload qualification."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import socket
import statistics
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

import asyncpg

from scripts.titan_local_workload import digest, observation, summarize

PLAN = Path(__file__).with_name("titan_postgres_wire_contract.json")
PLAN_SHA = "b6fbde9e24974754b86272a7b3325be238fe5f31ad0b4f79636548bd376574c1"
SOURCE_VER = "pgwire-v1"
TARGET_VER = "pgwire-fixture-v1"
TERMINAL_STATES = {"55P03", "40001", "40P01"}


def plan():
    b = PLAN.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(b).hexdigest() != PLAN_SHA:
        raise ValueError("Frozen contract changed")
    return json.loads(b)


def exact(operator, operands):
    if operator == "identity":
        return operands[0]
    if operator == "sum":
        return sum(operands)
    if operator == "dot_product":
        return sum(a * b for a, b in zip(operands[::2], operands[1::2], strict=True))
    if operator == "quotient_trunc":
        a, b = operands
        return (-1 if (a < 0) != (b < 0) else 1) * (abs(a) // abs(b))
    raise ValueError(operator)


@contextmanager
def native_cluster(pg_bin):
    """No contact with other databases; ephemeral random local authentication."""
    with tempfile.TemporaryDirectory(prefix="titan-nativepg-") as directory:
        root = Path(directory)
        data = root / "pg"
        pwfile = root / "initial"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        secret = secrets.token_hex(24)
        pwfile.write_text(secret + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env.update(
            PGHOST="127.0.0.1",
            PGPORT=str(port),
            PGUSER="wire_fixture",
            PGPASSWORD=secret,
            PGDATABASE="postgres",
        )

        def binary(name):
            path = Path(pg_bin) / name if pg_bin else Path(shutil.which(name) or "")
            if not path.is_file():
                raise FileNotFoundError(name)
            return str(path)

        subprocess.run(
            [
                binary("initdb"),
                "-D",
                str(data),
                "-U",
                "wire_fixture",
                "-A",
                "scram-sha-256",
                f"--pwfile={pwfile}",
                "--locale=C",
                "-E",
                "UTF8",
            ],
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        pwfile.unlink()
        ctl = [binary("pg_ctl"), "-D", str(data)]
        subprocess.run(
            [
                *ctl,
                "-l",
                str(root / "server.log"),
                "-o",
                f"-h 127.0.0.1 -p {port} -c unix_socket_directories=",
                "start",
            ],
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        opts = {
            "host": "127.0.0.1",
            "port": port,
            "user": "wire_fixture",
            "password": secret,
            "database": "postgres",
            "command_timeout": 3,
        }

        async def initialize():
            conn = await asyncpg.connect(**opts)
            try:
                await conn.execute(
                    "create table ledger(id integer primary key, amount integer); insert into ledger values(1,0)"
                )
                return await conn.fetchval("SHOW server_version")
            finally:
                await conn.close()

        try:
            yield opts, asyncio.run(initialize())
        finally:
            subprocess.run(
                [*ctl, "-m", "fast", "stop"],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )


async def native_attempt(opts, mode):
    """Reproduce actual PostgreSQL engine return/SQLSTATE; no synthetic errors."""
    a = await asyncpg.connect(**opts)
    b = None
    try:
        if mode == "lock":
            b = await asyncpg.connect(**opts)
            async with b.transaction():
                await b.execute("select * from ledger where id=1 for update")
                async with a.transaction():
                    return await a.fetchval(
                        "select 1 from ledger where id=1 for update nowait"
                    )
        if mode == "serialization":
            b = await asyncpg.connect(**opts)
            ta = a.transaction(isolation="serializable")
            tb = b.transaction(isolation="serializable")
            await ta.start()
            await tb.start()
            try:
                await a.fetchval("select amount from ledger where id=1")
                await b.fetchval("select amount from ledger where id=1")
                await b.execute("update ledger set amount=amount+1 where id=1")
                await tb.commit()
                await a.execute("update ledger set amount=amount+1 where id=1")
                await ta.commit()
                return 1
            except asyncpg.PostgresError:
                if a.is_in_transaction():
                    await ta.rollback()
                if b.is_in_transaction():
                    await tb.rollback()
                raise
        async with a.transaction():
            if mode == "constraint":
                await a.execute("insert into ledger values(1,0)")
            return await a.fetchval("select 1 from ledger where id=1 for update nowait")
    finally:
        if b is not None:
            await b.close()
        await a.close()


def acquire_case(name, profile, modes, omitted, spec, opts):
    cfg = spec["profiles"][profile]
    services = cfg["services"]
    hidden = {tuple(x) for x in omitted}
    start = time.perf_counter_ns()
    trials = []
    traces = []
    pg_samples = []
    queues = []
    health = {}
    configs = []
    pg_attempts = Counter()
    slot = queue.Queue(1)
    if modes.get("mail_queue") == "full":
        slot.put_nowait("occupied")
    operations = {
        op: (svc, operator, value) for svc, op, operator, value in spec["operations"]
    }

    def clock():
        return time.perf_counter_ns() - start

    with tempfile.TemporaryDirectory() as directory:
        config_path = Path(directory) / "current-version"
        config_path.write_text(
            "v2" if modes.get("config") in {"wrong", "restored", "stale"} else "v1"
        )
        server = None

        def call(path, trace, parent=None, operands=None):
            conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            try:
                headers = {"x-trace": trace}
                if parent:
                    headers["x-parent"] = parent
                if operands is not None:
                    headers["x-operands"] = json.dumps(operands)
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                return (
                    response.status,
                    response.getheader("x-span"),
                    json.loads(response.read()),
                )
            finally:
                conn.close()

        def single(service, operation, operands, scope):
            if service == "inventory_db":
                pg_attempts[scope["trace"]] += 1
                mode = modes.get("inventory_db", "ok")
                if mode == "retry":
                    mode = "lock" if pg_attempts[scope["trace"]] == 1 else "ok"
                begin = clock()
                state = None
                try:
                    return asyncio.run(native_attempt(opts, mode)), "identity", [1]
                except asyncpg.PostgresError as exc:
                    state = exc.sqlstate
                    raise
                finally:
                    pg_samples.append({"code": state, "elapsed_ns": clock() - begin})
            if service == "mail_queue":
                begin = clock()
                depth = slot.qsize()
                blocked = slot.full()
                failed = False
                try:
                    slot.put("job", timeout=spec["queue_timeout_ms"] / 1000)
                except queue.Full:
                    failed = True
                    raise
                finally:
                    queues.append(
                        {
                            "depth": depth,
                            "blocked": blocked,
                            "failed": failed,
                            "ns": clock() - begin,
                        }
                    )
                slot.get_nowait()
                return 1, "identity", [1]
            _, operator, _ = operations[operation]
            value = exact(operator, operands)
            if modes.get(operation) == "wrong":
                if operator == "dot_product":
                    value = sum(
                        a * b
                        for a, b in zip(
                            operands[::2], reversed(operands[1::2]), strict=True
                        )
                    )
                elif operator == "quotient_trunc":
                    value = operands[0] // operands[1]
                else:
                    value += 1
            return value, operator, operands

        def gateway(scope):
            groups = []
            returned = []
            failed = []

            def sequence(path, service, operands, retries):
                attempts = []
                for _ in range(retries + 1):
                    status, span_id, body = call(
                        path, scope["trace"], scope["span"], operands
                    )
                    scope["children"].append(span_id)
                    attempts.append(
                        {
                            "span_id": span_id,
                            "outcome": "RETURNED" if status == 200 else "FAILED",
                        }
                    )
                    if status == 200:
                        returned.append(body["value"])
                        break
                if status >= 400:
                    failed.append(span_id)
                groups.append(
                    {"service": service, "call_id": uuid4().hex, "attempts": attempts}
                )

            sequence("/op/inventory_db/reserve", "inventory_db", [1], 1)
            for op in ("quote_sum", "quote_dot", "quote_share"):
                sequence("/op/quote/" + op, "quote", operations[op][2], 0)
            if "mail_queue" in services:
                sequence("/op/mail_queue/acknowledge", "mail_queue", [1], 0)
            # Configuration identity has its own observable read. It is not
            # silently inferred from unrelated workflow responses.
            return returned, failed, groups

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body, span=None):
                raw = json.dumps(body).encode()
                self.send_response(status)
                if span:
                    self.send_header("x-span", span)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith("/health/"):
                    self.reply(200, {"alive": True})
                    return
                if self.path == "/config-read":
                    self.reply(200, {"loaded_revision": config_path.read_text()})
                    return
                service = (
                    "gateway" if self.path == "/workflow" else self.path.split("/")[2]
                )
                op = (
                    "workflow" if service == "gateway" else self.path.rsplit("/", 1)[-1]
                )
                operands = json.loads(self.headers.get("x-operands", "[]"))
                trace = self.headers["x-trace"]
                span = uuid4().hex
                scope = {"trace": trace, "span": span, "children": []}
                start_ns = clock()
                value = None
                exception = None
                state = None
                failed = []
                groups = []
                try:
                    if service == "gateway":
                        returned, failed, groups = gateway(scope)
                        if failed:
                            status, outcome = 503, "dependency_rejection"
                        else:
                            value, operator, operands = sum(returned), "sum", returned
                            status, outcome = 200, "success"
                    else:
                        value, operator, operands = single(service, op, operands, scope)
                        status, outcome = 200, "success"
                except (asyncpg.PostgresError, queue.Full) as exc:
                    exception = type(exc).__name__
                    state = getattr(exc, "sqlstate", None)
                    status, outcome = 503, "local_exception"
                end_ns = clock()
                execution = {
                    "trial_id": span,
                    "operation": op,
                    "outcome": {
                        "success": "RETURNED",
                        "local_exception": "EXCEPTION",
                        "dependency_rejection": "DEPENDENCY_FAILURE",
                    }[outcome],
                    "dependency_attempts": groups,
                }
                functional = None
                if value is not None:
                    functional = {
                        "trial_id": span,
                        "operation": op,
                        "expected": exact(operator, operands),
                        "actual": value,
                        "equality_contract": {
                            "operator": operator,
                            "operands": operands,
                        },
                    }
                    execution.update(expected=functional["expected"], actual=value)
                if exception:
                    execution["exception_type"] = exception
                if service == "inventory_db":
                    execution["database_engine"] = "postgres"
                    if state:
                        execution["sqlstate"] = state
                trials.append(
                    {
                        "service": service,
                        "execution": execution,
                        "functional": functional,
                    }
                )
                traces.append(
                    {
                        "trace_id": trace,
                        "span_id": span,
                        "parent_span_id": self.headers.get("x-parent"),
                        "service": service,
                        "started_ns": start_ns,
                        "ended_ns": end_ns,
                        "status_code": status,
                        "outcome": outcome,
                        "child_span_ids": scope["children"],
                        "failed_dependency_span_ids": failed,
                        "contract_violations": int(
                            functional is not None
                            and functional["actual"] != functional["expected"]
                        ),
                    }
                )
                self.reply(
                    status,
                    {"value": value}
                    if status == 200
                    else {"error": "operation failed"},
                    span,
                )

        def read_config(legacy=False, freshness=300):
            _, _, body = call("/config-read", uuid4().hex)
            actual = body["loaded_revision"]
            observed = datetime.now(UTC)
            if legacy:
                payload = {
                    "expected_version": "v1",
                    "observed_version": actual,
                    "config_mismatch": actual != "v1",
                    "change_detected": actual != "v1",
                }
            else:
                payload = {
                    "config_measurement_available": True,
                    "configuration_measurement_scope": "registered_loaded_revision",
                    "expected_loaded_revision": "v1",
                    "observed_loaded_revision": actual,
                    "config_mismatch": actual != "v1",
                    "change_detected": None,
                }
            configs.append(
                {
                    "payload": payload,
                    "observed_at": observed.isoformat(),
                    "freshness": freshness,
                    "availability": "OBSERVED",
                }
            )

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        th = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        th.start()
        try:
            if "config" in services:
                mode = modes.get("config")
                if mode in {"restored", "stale"}:
                    read_config(legacy=True, freshness=1 if mode == "stale" else 300)
                    # Real measured file restoration, not manufactured timestamps.
                    config_path.write_text("v1")
                    if mode == "stale":
                        time.sleep(1.15)
                    elif ("config", "deployment_config_change") in hidden:
                        configs.append(
                            {
                                "payload": {},
                                "observed_at": datetime.now(UTC).isoformat(),
                                "freshness": 300,
                                "availability": "MISSING",
                            }
                        )
                    else:
                        read_config(legacy=True)
                else:
                    read_config()
            for _ in range(spec["requests"]):
                call("/workflow", uuid4().hex)
            for service in ["gateway", *services]:
                status, _, body = call("/health/" + service, uuid4().hex)
                health[service] = {
                    "status_code": status,
                    "healthy": body["alive"] is True and status == 200,
                    "probe_scope": "process_liveness",
                }
        finally:
            server.shutdown()
            server.server_close()
            th.join(timeout=2)
    if (
        len([e for e in traces if e["service"] == "gateway"]) != spec["requests"]
        or len(pg_samples) < spec["requests"]
    ):
        raise RuntimeError("missing actual native operation capture")
    rows = []

    def add(kind, svc, payload):
        rows.append(
            observation(kind, svc, {}, "MISSING")
            if (svc, kind) in hidden
            else observation(kind, svc, payload)
        )

    for svc in ["gateway", *services]:
        add("service_health", svc, health[svc])
        sample = [r for r in trials if r["service"] == svc]
        if not sample:
            continue
        ex = [r["execution"] for r in sample]
        fx = [r["functional"] for r in sample if r["functional"] is not None]
        metric = {
            "anomalous": False,
            "max_shift_score": 0,
            "attempted_sample_count": len(ex),
            "completed_sample_count": len(fx),
            "functional_observations": fx,
            "execution_observations": ex,
            "contract_failures": sum(r["actual"] != r["expected"] for r in fx),
        }
        add("timeseries_metrics", svc, metric)
        errors = Counter(
            r.get("exception_type", "upstream")
            for r in ex
            if r["outcome"] != "RETURNED"
        )
        add(
            "application_logs",
            svc,
            {
                "error_count": sum(errors.values()),
                "total_lines": len(ex),
                "error_ratio": sum(errors.values()) / len(ex),
                "error_categories": dict(errors),
            },
        )
        if svc == "inventory_db":
            add(
                "runtime_diagnostics",
                svc,
                {
                    **metric,
                    "process_running": True,
                    "schema_present": True,
                    "database_engine": "postgres",
                    "native_attempt_count": len(pg_samples),
                    "native_terminal_sqlstates": [
                        r["code"] for r in pg_samples if r["code"]
                    ],
                    "native_elapsed_ms": statistics.median(
                        r["elapsed_ns"] for r in pg_samples
                    )
                    / 1e6,
                },
            )
        if svc == "mail_queue":
            add(
                "resource_queue_metrics",
                svc,
                {
                    "saturated": all(r["blocked"] for r in queues),
                    "queue_depth": max(r["depth"] for r in queues),
                    "queue_capacity": slot.maxsize,
                    "blocked_enqueue_count": sum(r["blocked"] for r in queues),
                    "failed_enqueue_count": sum(r["failed"] for r in queues),
                    "enqueue_attempt_count": len(queues),
                    "queue_wait_ms": statistics.median(r["ns"] for r in queues) / 1e6,
                    "pool_utilization": float(
                        max(r["depth"] for r in queues) / slot.maxsize
                    ),
                },
            )
    for r in configs:
        rows.append(
            {
                **observation(
                    "deployment_config_change",
                    "config",
                    r["payload"],
                    r["availability"],
                ),
                "source_observed_at": r["observed_at"],
                "freshness": r["freshness"],
            }
        )
    add(
        "service_dependencies",
        "gateway",
        {"edges": [["gateway", svc] for svc in services if svc != "config"]},
    )
    for trace in sorted({r["trace_id"] for r in traces}):
        group = [r for r in traces if r["trace_id"] == trace]
        stats = {}
        for span in group:
            if span["parent_span_id"]:
                key = "gateway->" + span["service"]
                v = stats.setdefault(key, {"calls": 0, "errors": 0})
                v["calls"] += 1
                v["errors"] += int(span["status_code"] >= 400)
        add(
            "distributed_traces",
            "gateway",
            {
                "spans": group,
                "edges": [k.split("->") for k in stats],
                "edge_stats": stats,
            },
        )
    return {
        "case": name,
        "profile": profile,
        "records": rows,
        "observed_at": datetime.now(UTC).isoformat(),
        "business_spans": len(traces),
        "actual_liveness_gets": len(health),
        "actual_config_calls": sum(r["availability"] == "OBSERVED" for r in configs),
    }


def acquire(pg_bin):
    spec = plan()
    cases = []
    with native_cluster(pg_bin) as (opts, version):
        for name, profile, modes, omitted, truth in spec["cases"]:
            r = acquire_case(name, profile, modes, omitted, spec, opts)
            r["truth"] = truth
            cases.append(r)
    return {
        "protocol_sha256": PLAN_SHA,
        "cases_sha256": digest(cases),
        "cases": cases,
        "postgres_server_version": version,
        "asyncpg_version": asyncpg.__version__,
    }


def normalize(rows, at):
    from backend.investigator.evidence_model import build_evidence_record
    from backend.probes.read_only_collectors import collect_request_trace_evidence

    out = []
    for i, row in enumerate(rows):
        kind = row["kind"]
        svc = row["target"]
        payload = row["payload"]
        source = (
            "ops.runtime"
            if kind == "runtime_diagnostics"
            else "ops.config"
            if kind == "deployment_config_change"
            else f"pgwire:{kind}:{svc}"
        )
        stamp = (
            datetime.fromisoformat(row["source_observed_at"])
            if row.get("source_observed_at")
            else at
        )
        if kind == "distributed_traces" and row["availability"] == "OBSERVED":
            out.append(
                collect_request_trace_evidence(
                    svc,
                    payload["spans"],
                    source_id=f"pgwire:trace:{i}",
                    observed_at=stamp,
                    ingested_at=stamp,
                )
            )
            payload = {k: v for k, v in payload.items() if k != "spans"}
            source = f"compact:{i}"
        out.append(
            build_evidence_record(
                source_kind=kind,
                target_service=svc,
                source_id=source,
                source_version=SOURCE_VER,
                target_version=TARGET_VER,
                observed_at=stamp,
                ingested_at=stamp,
                freshness_window_seconds=row.get("freshness", 300),
                evidence_id=f"ev-{i}",
                payload=payload,
                availability=row["availability"],
            )
        )
    return out


def fixed_scope(records, cfg, now):
    # Independent bounded comparator: terminal SQLSTATE and exact current data,
    # recovered attempts excluded from terminal local fault claims.
    by_scope = {}
    for r in records:
        key = r["kind"], r["target"]
        if key not in by_scope or r.get("source_observed_at", "") >= by_scope[key].get(
            "source_observed_at", ""
        ):
            by_scope[key] = r
    superseded = set()
    parent = by_scope.get(("timeseries_metrics", "gateway"), {}).get("payload", {})
    for exe in parent.get("execution_observations", []):
        for group in exe.get("dependency_attempts", []):
            attempts = group["attempts"]
            if attempts and attempts[-1]["outcome"] == "RETURNED":
                superseded.update(
                    a["span_id"] for a in attempts[:-1] if a["outcome"] == "FAILED"
                )
    required = {s: [] for s, *_ in cfg["required_probes"]["timeseries_metrics"]}
    for s, op, operator, v in cfg["required_probes"]["timeseries_metrics"]:
        required[s].append((op, operator, v))
    complete = True
    sites = set()
    for kind, cells in cfg["observation_roster"].items():
        for svc, *_, measurement in cells:
            row = by_scope.get((kind, svc))
            if not row or row["availability"] != "OBSERVED":
                complete = False
                continue
            if row.get("source_observed_at") and (
                now - datetime.fromisoformat(row["source_observed_at"])
            ).total_seconds() > row.get("freshness", 300):
                complete = False
                continue
            payload = row["payload"]
            m = measurement[0]
            if m == "transport_health":
                valid = (
                    payload.get("status_code") == 200 and payload.get("healthy") is True
                )
            elif m == "queue_admission":
                valid = (
                    0
                    <= payload["failed_enqueue_count"]
                    <= payload["blocked_enqueue_count"]
                    <= payload["enqueue_attempt_count"]
                    and payload["enqueue_attempt_count"] > 0
                )
                if valid and payload["failed_enqueue_count"] > 0:
                    sites.add(svc)
            elif m == "config_version":
                actual = payload.get(
                    "observed_loaded_revision", payload.get("observed_version")
                )
                valid = actual in {"v1", "v2"}
                if valid and actual != measurement[1]:
                    sites.add(svc)
            else:
                executions = {
                    r["trial_id"]: r
                    for r in payload.get("execution_observations", [])
                    if r["trial_id"] not in superseded
                }
                op_specs = required[svc]
                matched = set()
                for sample in payload.get("functional_observations", []):
                    item = executions.get(sample["trial_id"])
                    op = next(
                        (x for x in op_specs if x[0] == sample["operation"]), None
                    )
                    if (
                        item is None
                        or item["outcome"] != "RETURNED"
                        or item["dependency_attempts"]
                        or op is None
                    ):
                        continue
                    operation, operator, operands = op
                    if sample["equality_contract"] == {
                        "operator": operator,
                        "operands": operands,
                    } and sample["expected"] == exact(operator, operands):
                        if (
                            m == "postgres_terminal"
                            and item.get("database_engine") != "postgres"
                        ):
                            continue
                        matched.add(operation)
                        if sample["actual"] != sample["expected"]:
                            sites.add(svc)
                if m == "postgres_terminal":
                    failure = any(
                        e.get("operation") == measurement[1]
                        and e.get("database_engine") == "postgres"
                        and e["outcome"] == "EXCEPTION"
                        and e.get("sqlstate") in TERMINAL_STATES
                        for e in executions.values()
                    )
                    if failure:
                        sites.add(svc)
                    valid = failure or measurement[1] in matched
                else:
                    valid = all(op in matched for op, _, _ in op_specs)
            complete = complete and valid
    scope = (
        "OBSERVED_SCOPE_FAULT"
        if sites
        else ("OBSERVED_SCOPE_CLEAN" if complete else "OBSERVED_SCOPE_INCOMPLETE")
    )
    return sorted(sites), "RECOMMEND_RECOVERY" if sites else "ABSTAIN", scope, complete


def evaluate(frozen):
    from backend.investigator.adaptive_robust import run_robust_adaptive_investigation

    spec = plan()
    if (
        frozen["protocol_sha256"] != PLAN_SHA
        or digest(frozen["cases"]) != frozen["cases_sha256"]
        or [(r["case"], r["profile"], r["truth"]) for r in frozen["cases"]]
        != [(r[0], r[1], r[-1]) for r in spec["cases"]]
    ):
        raise ValueError("frozen population changed")
    costs = spec["authorized_probes"]
    supported = inspect.signature(run_robust_adaptive_investigation).parameters
    lanes = {
        k: []
        for k in ("default", "diversified", "roster", "fixed_primary", "fixed_alt")
    }
    blocked = {}
    if "observation_proof_dependencies" in supported:
        lanes["profile_optimized"] = []
    for c in frozen["cases"]:
        cfg = spec["profiles"][c["profile"]]
        ts = datetime.fromisoformat(c["observed_at"])
        records = normalize(c["records"], ts)
        # Authorized physically applicable source families; a missing declared
        # current cell remains a paid possible source, never omitted as gold.
        avail = {
            k: [r for r in records if r.source_kind == k]
            for k in costs
            if any(r.source_kind == k for r in records)
        }
        required = {
            kind: tuple((s, op, operator, tuple(v)) for s, op, operator, v in cells)
            for kind, cells in cfg["required_probes"].items()
        }
        roster = {
            kind: tuple(
                (s, source, version, rev, tuple(m))
                for s, source, version, rev, m in cells
            )
            for kind, cells in cfg["observation_roster"].items()
        }
        for lane in lanes:
            begin = time.perf_counter_ns()
            scope = complete = None
            if lane.startswith("fixed"):
                chosen = cfg[lane]
                cost = sum(costs[k] for k in chosen)
                roots, decision, scope, complete = fixed_scope(
                    [r for r in c["records"] if r["kind"] in chosen], cfg, ts
                )
            else:
                opts = (
                    {"diversified_cross_check": True} if lane == "diversified" else {}
                )
                if lane in ("roster", "profile_optimized"):
                    opts = {"required_probes": required, "observation_roster": roster}
                # An empty, explicit portfolio-dependency declaration enables the
                # new scope planner where supported; no synthetic dependencies.
                if lane == "profile_optimized":
                    opts["observation_proof_dependencies"] = ()
                try:
                    result = run_robust_adaptive_investigation(
                        available_probes=avail,
                        probe_costs=costs,
                        now=ts,
                        **cfg["budget"],
                        **opts,
                    )
                except ValueError as exc:
                    if lane not in ("roster", "profile_optimized"):
                        raise
                    blocked.setdefault(lane, []).append(
                        {"case": c["case"], "error": str(exc)}
                    )
                    continue
                report = result["report"]
                roots = sorted({r["service"] for r in report.root_causes})
                decision = report.decision
                scope = report.evidence_summary.get("observation_roster_status")
                complete = report.evidence_summary.get("observation_roster_complete")
                chosen = result["probed_kinds"]
                cost = result["probe_cost_units"]
            lanes[lane].append(
                {
                    "case": c["case"],
                    "truth": c["truth"],
                    "roots": roots,
                    "decision": decision,
                    "scope_status": scope,
                    "scope_complete": complete,
                    "selected": list(chosen),
                    "cost": cost,
                    "ms": (time.perf_counter_ns() - begin) / 1e6,
                }
            )
    incomplete = set()
    for name, profile, modes, omitted, _ in spec["cases"]:
        cfg = spec["profiles"][profile]
        kinds = set(cfg["observation_roster"])
        if (
            len(kinds) > cfg["budget"]["max_probes"]
            or sum(costs[k] for k in kinds) > cfg["budget"]["max_cost_units"]
            or omitted
            or modes.get("config") == "stale"
            or modes.get("inventory_db") == "constraint"
        ):
            incomplete.add(name)
    summary = {
        k: {
            **summarize(v),
            "fault_exact": sum(
                bool(r["truth"])
                and set(r["truth"]) == set(r["roots"])
                and r["decision"] != "ABSTAIN"
                for r in v
            ),
            "scoped_fault_exact": sum(
                bool(r["truth"])
                and set(r["truth"]) == set(r["roots"])
                and r["scope_status"] == "OBSERVED_SCOPE_FAULT"
                for r in v
            ),
            "verified_scope_clean": sum(
                not r["truth"]
                and r["case"] not in incomplete
                and r["scope_status"] == "OBSERVED_SCOPE_CLEAN"
                and r["scope_complete"] is True
                for r in v
            ),
            "false_scope_clean": sum(
                (bool(r["truth"]) or r["case"] in incomplete)
                and r["scope_status"] == "OBSERVED_SCOPE_CLEAN"
                for r in v
            ),
            "raw_false_or_incomplete_clear": sum(
                (bool(r["truth"]) or r["case"] in incomplete)
                and r["decision"] == "NO_FAULT_CONFIRMED"
                for r in v
            ),
            "cost_total": sum(r["cost"] for r in v),
            "reads": sum(len(r["selected"]) for r in v),
            "max_cost": max(r["cost"] for r in v),
        }
        for k, v in lanes.items()
        if k not in blocked
    }
    return {
        "protocol_sha256": PLAN_SHA,
        "cases_sha256": frozen["cases_sha256"],
        "summary": summary,
        "predictions": lanes,
        "blocked_lanes": blocked,
        "fault_cases": sum(bool(r[-1]) for r in spec["cases"]),
        "complete_clean_controls": sum(
            not r[-1] and r[0] not in incomplete for r in spec["cases"]
        ),
        "unavailable_incomplete_controls": len(incomplete),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("capture", "score"))
    p.add_argument("input", type=Path)
    p.add_argument("output", type=Path, nargs="?")
    p.add_argument("--pg-bin")
    a = p.parse_args()
    if a.mode == "capture":
        out = acquire(a.pg_bin)
        dest = a.input
    elif a.output:
        out = evaluate(json.loads(a.input.read_text(encoding="utf-8")))
        dest = a.output
    else:
        p.error("score requires output")
    dest.write_text(json.dumps(out, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            out.get(
                "summary",
                {"cases": len(out.get("cases", [])), "sha256": out["cases_sha256"]},
            )
        )
    )


if __name__ == "__main__":
    main()
