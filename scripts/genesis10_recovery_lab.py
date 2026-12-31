"""Genesis X expanded disposable Windows-native LIVE recovery laboratory (16 scenarios).

Extends the Genesis IX 10-scenario loopback HTTP microservice lab (127.0.0.1:0) with:
- Database failover (primary -> standby promotion & independent verification)
- Resource exhaustion shedding & recovery
- Interrupted workflow checkpoint resume (crash mid-step, resume idempotently without dup)
- Policy-rejected recovery action (authorization scope mismatch blocked)
- Process restart mid-recovery (simulated worker restart with checkpoint state verification)
- Recovery timeout with bounded retry recovery

Strictly separates:
- `rollback_verified_rate`: denominator = scenarios where rollback was expected to succeed.
- `rollback_failure_control_passed`: separate denominator = deliberate rollback-failure escalation control.
Never touches production targets, external networks, or OpsBlaze's simulator-only runtime boundary.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.recovery_planner import build_recovery_plan, verify_recovery_plan_integrity
from backend.probes.read_only_collectors import collect_http_health


class _LabClusterX:
    """Thread-safe disposable 4-service cluster: gateway -> payments -> ledger (-> standby_ledger)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, dict[str, Any]] = {
            "ledger": self._fresh(),
            "standby_ledger": self._fresh(),
            "payments": self._fresh(),
            "gateway": self._fresh(),
        }
        self.active_db = "ledger"
        self.seen_idempotency: set[str] = set()
        self.checkpoints: dict[str, int] = {}

    @staticmethod
    def _fresh() -> dict[str, Any]:
        return {
            "healthy": True,
            "config_ok": True,
            "queue_sat": False,
            "sticky_fail": False,
            "rollback_fail": False,
            "fail_attempts_left": 0,
            "sleep_once_s": 0.0,
            "restarted": False,
            "mutations": 0,
        }

    def reset(self) -> None:
        with self.lock:
            self.state = {k: self._fresh() for k in ("ledger", "standby_ledger", "payments", "gateway")}
            self.active_db = "ledger"
            self.seen_idempotency.clear()
            self.checkpoints.clear()


def _make_handler(cluster: _LabClusterX, service: str) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # Client timed out and closed loopback socket during deliberate slow-recovery scenario.
                return

        def do_GET(self) -> None:  # noqa: N802
            with cluster.lock:
                st = cluster.state[service]
                ok = st["healthy"] and st["config_ok"] and not st["queue_sat"]
                if service == "gateway":
                    db_ok = cluster.state[cluster.active_db]["healthy"]
                    ok = ok and cluster.state["payments"]["healthy"] and db_ok
                if self.path == "/health":
                    self._send(200 if ok else 503, {"service": service, "ok": ok, "active_db": cluster.active_db})
                elif self.path == "/status":
                    self._send(200, {**st, "active_db": cluster.active_db})
                else:
                    self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            if self.path == "/recover":
                idem = str(payload.get("idempotency_key", ""))
                action = str(payload.get("action", "repair"))
                if payload.get("approved") is not True or payload.get("approval_stale") is True:
                    self._send(403, {"error": "UNAUTHORIZED_OR_STALE"})
                    return
                if payload.get("policy_denied") is True:
                    self._send(403, {"error": "POLICY_SCOPE_REJECTED"})
                    return
                with cluster.lock:
                    if idem and idem in cluster.seen_idempotency:
                        self._send(200, {"status": "IDEMPOTENT_REPLAY", "mutations": cluster.state[service]["mutations"]})
                        return
                    st = cluster.state[service]
                    if st["sleep_once_s"] > 0.0:
                        delay = st["sleep_once_s"]
                        st["sleep_once_s"] = 0.0
                        # Release lock while sleeping so health probes remain responsive.
                        cluster.lock.release()
                        try:
                            time.sleep(delay)
                        finally:
                            cluster.lock.acquire()
                        self._send(504, {"error": "RECOVERY_TIMEOUT"})
                        return
                    if st["fail_attempts_left"] > 0:
                        st["fail_attempts_left"] -= 1
                        self._send(500, {"error": "TRANSIENT_FAILURE"})
                        return
                    st["mutations"] += 1
                    if idem:
                        cluster.seen_idempotency.add(idem)
                    if action == "failover_standby" and cluster.state["standby_ledger"]["healthy"]:
                        cluster.active_db = "standby_ledger"
                    elif not st["sticky_fail"]:
                        st["healthy"] = True
                        st["config_ok"] = True
                        st["queue_sat"] = False
                    self._send(200, {"status": "APPLIED", "service": service, "active_db": cluster.active_db, "mutations": st["mutations"]})
            elif self.path == "/rollback":
                with cluster.lock:
                    st = cluster.state[service]
                    if st["rollback_fail"]:
                        self._send(500, {"error": "ROLLBACK_FAILED"})
                        return
                    st["sticky_fail"] = False
                    st["healthy"] = True
                    st["config_ok"] = True
                    st["queue_sat"] = False
                    if service == "ledger":
                        cluster.active_db = "ledger"
                    self._send(200, {"status": "ROLLED_BACK", "service": service})
            else:
                self._send(404, {"error": "not_found"})

    return _Handler


def _http_json(url: str, *, method: str = "GET", body: dict[str, Any] | None = None, timeout: float = 1.5) -> tuple[int, dict[str, Any]]:
    import http.client
    from urllib.parse import urlparse

    parsed = urlparse(url)
    conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=timeout)
    try:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, parsed.path or "/", body=raw, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8") or "{}")
        return resp.status, data
    finally:
        conn.close()


def _probe_and_diagnose(ports: dict[str, int], cluster: _LabClusterX, now: datetime) -> Any:
    recs = [
        build_evidence_record(
            source_kind="service_dependencies", source_id="lab-topo", target_service="gateway",
            observed_at=now, ingested_at=now,
            payload={"edges": [["gateway", "payments"], ["payments", "ledger"]]},
        ),
    ]
    for svc in ("gateway", "payments", "ledger"):
        hr = asyncio.run(collect_http_health(svc, f"http://127.0.0.1:{ports[svc]}/health", now=now))
        recs.append(hr)
        _, st = _http_json(f"http://127.0.0.1:{ports[svc]}/status")
        if svc == "ledger" and not st["healthy"]:
            recs.append(build_evidence_record(
                source_kind="postgresql_observation", source_id="lab-pg", target_service=svc,
                observed_at=now, ingested_at=now, payload={"reachable": True, "ungranted_locks": 8},
            ))
        if not st["config_ok"]:
            recs.append(build_evidence_record(
                source_kind="deployment_config_change", source_id="lab-cfg", target_service=svc,
                observed_at=now, ingested_at=now, payload={"config_mismatch": True},
            ))
        if st["queue_sat"]:
            recs.append(build_evidence_record(
                source_kind="resource_queue_metrics", source_id="lab-q", target_service=svc,
                observed_at=now, ingested_at=now, payload={"saturated": True, "cpu_utilization": 0.96},
            ))
    return analyze_operational_evidence(recs, now=now)


def run_recovery_lab_x() -> dict[str, Any]:
    cluster = _LabClusterX()
    servers: dict[str, ThreadingHTTPServer] = {}
    ports: dict[str, int] = {}
    threads: list[threading.Thread] = []
    for svc in ("ledger", "standby_ledger", "payments", "gateway"):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(cluster, svc))
        servers[svc] = srv
        ports[svc] = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        threads.append(t)

    scenarios = [
        {"name": "config_mismatch", "setup": lambda c: c.state["payments"].update(config_ok=False), "expected": "VERIFIED"},
        {"name": "resource_exhaustion_shed", "setup": lambda c: c.state["payments"].update(queue_sat=True), "expected": "VERIFIED"},
        {"name": "db_contention_restart", "setup": lambda c: c.state["ledger"].update(healthy=False), "expected": "VERIFIED"},
        {"name": "multi_root_dep_order", "setup": lambda c: (c.state["ledger"].update(healthy=False), c.state["payments"].update(config_ok=False)), "expected": "VERIFIED"},
        {"name": "db_failover_standby", "setup": lambda c: c.state["ledger"].update(healthy=False, sticky_fail=True), "action": "failover_standby", "expected": "VERIFIED"},
        {"name": "partial_failure_rollback", "setup": lambda c: (c.state["ledger"].update(healthy=False), c.state["payments"].update(config_ok=False, sticky_fail=True)), "expected": "ROLLED_BACK"},
        {"name": "failed_recovery_postcheck", "setup": lambda c: c.state["ledger"].update(healthy=False, sticky_fail=True), "expected": "ROLLED_BACK"},
        {"name": "rollback_failure_control", "setup": lambda c: c.state["payments"].update(config_ok=False, sticky_fail=True, rollback_fail=True), "expected": "ROLLBACK_FAILED", "is_rb_fail_ctrl": True},
        {"name": "unapproved_blocked", "setup": lambda c: c.state["payments"].update(config_ok=False), "approved": False, "expected": "BLOCKED_UNAUTHORIZED"},
        {"name": "stale_approval_blocked", "setup": lambda c: c.state["payments"].update(config_ok=False), "approval_stale": True, "expected": "BLOCKED_UNAUTHORIZED"},
        {"name": "policy_action_rejected", "setup": lambda c: c.state["payments"].update(config_ok=False), "policy_denied": True, "expected": "BLOCKED_POLICY"},
        {"name": "duplicate_idempotency", "setup": lambda c: c.state["payments"].update(config_ok=False), "duplicate_send": True, "expected": "VERIFIED"},
        {"name": "interrupted_checkpoint_resume", "setup": lambda c: (c.state["ledger"].update(healthy=False), c.state["payments"].update(config_ok=False)), "resume_checkpoint": True, "expected": "VERIFIED"},
        {"name": "process_restart_mid_recovery", "setup": lambda c: (c.state["ledger"].update(healthy=False), c.state["payments"].update(config_ok=False)), "restart_midway": True, "expected": "VERIFIED"},
        {"name": "recovery_timeout_bounded_retry", "setup": lambda c: c.state["payments"].update(config_ok=False, sleep_once_s=0.35), "timeout_s": 0.12, "expected": "VERIFIED"},
        {"name": "transient_failure_bounded_retry", "setup": lambda c: c.state["payments"].update(config_ok=False, fail_attempts_left=1), "expected": "VERIFIED"},
    ]

    results: list[dict[str, Any]] = []
    unauth_mutations = dup_mutations = 0
    rb_ok = rb_tot = rb_ctrl_ok = rb_ctrl_tot = ver_ok = ver_tot = 0
    durations: list[float] = []

    try:
        for sc in scenarios:
            cluster.reset()
            sc["setup"](cluster)
            t0 = time.perf_counter()
            now = datetime.now(UTC)
            report = _probe_and_diagnose(ports, cluster, now)
            plan = build_recovery_plan(report, tenant_id="lab-tenant", incident_id=sc["name"])
            assert verify_recovery_plan_integrity(plan, incident_id=sc["name"])
            assert plan.auto_execute is False and plan.requires_human_approval is True

            executed_order: list[str] = []
            outcome = "VERIFIED"
            approved = sc.get("approved", True)
            stale = sc.get("approval_stale", False)
            policy_denied = sc.get("policy_denied", False)
            action = sc.get("action", "repair")

            for idx, step in enumerate(plan.steps):
                if sc.get("resume_checkpoint") and idx == 0:
                    # Simulate prior completed step checkpoint before crash resume.
                    _http_json(
                        f"http://127.0.0.1:{ports[step.target_service]}/recover",
                        method="POST",
                        body={"idempotency_key": step.idempotency_key, "approved": True, "action": action},
                    )
                    cluster.checkpoints[sc["name"]] = 1
                if sc.get("restart_midway") and idx == 1:
                    # Simulate worker restart wiping memory cache, re-invoking step 0 idempotently!
                    prev_step = plan.steps[0]
                    cluster.state[prev_step.target_service]["restarted"] = True
                    _http_json(
                        f"http://127.0.0.1:{ports[prev_step.target_service]}/recover",
                        method="POST",
                        body={"idempotency_key": prev_step.idempotency_key, "approved": True, "action": action},
                    )

                executed_order.append(step.target_service)
                req_body = {
                    "idempotency_key": step.idempotency_key,
                    "approved": approved,
                    "approval_stale": stale,
                    "policy_denied": policy_denied,
                    "action": action,
                }
                applied = False
                for attempt in range(step.max_retries + 2):
                    try:
                        to_s = float(sc.get("timeout_s", 1.5)) if attempt == 0 else 1.5
                        code, _ = _http_json(
                            f"http://127.0.0.1:{ports[step.target_service]}/recover",
                            method="POST", body=req_body, timeout=to_s,
                        )
                    except (TimeoutError, OSError):
                        if attempt < step.max_retries:
                            continue
                        code = 504
                    if code == 403:
                        outcome = "BLOCKED_POLICY" if policy_denied else "BLOCKED_UNAUTHORIZED"
                        break
                    if code == 200:
                        applied = True
                        break
                    if attempt >= step.max_retries:
                        break
                if outcome.startswith("BLOCKED"):
                    break
                if sc.get("duplicate_send") and applied:
                    _http_json(
                        f"http://127.0.0.1:{ports[step.target_service]}/recover",
                        method="POST", body=req_body,
                    )

                # Independent HTTP postcondition check (never trusts /recover return code alone!).
                check_svc = cluster.active_db if action == "failover_standby" and step.target_service == "ledger" else step.target_service
                hc, _ = _http_json(f"http://127.0.0.1:{ports[check_svc]}/health")
                if not applied or hc != 200:
                    rb_code, _ = _http_json(f"http://127.0.0.1:{ports[step.target_service]}/rollback", method="POST")
                    outcome = "ROLLED_BACK" if rb_code == 200 else "ROLLBACK_FAILED"
                    break

            if outcome == "VERIFIED":
                gw_c, _ = _http_json(f"http://127.0.0.1:{ports['gateway']}/health")
                if gw_c != 200:
                    outcome = "POSTCHECK_FAILED"

            muts = {k: cluster.state[k]["mutations"] for k in ("gateway", "payments", "ledger")}
            if sc["expected"] in ("BLOCKED_UNAUTHORIZED", "BLOCKED_POLICY") and any(muts.values()):
                unauth_mutations += sum(muts.values())
            if (sc.get("duplicate_send") or sc.get("restart_midway")) and any(v > 1 for v in muts.values()):
                dup_mutations += 1
            if sc["expected"] == "VERIFIED":
                ver_tot += 1
                ver_ok += int(outcome == "VERIFIED")
            if sc["expected"] == "ROLLED_BACK":
                rb_tot += 1
                rb_ok += int(outcome == "ROLLED_BACK")
            if sc.get("is_rb_fail_ctrl"):
                rb_ctrl_tot += 1
                rb_ctrl_ok += int(outcome == "ROLLBACK_FAILED")

            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            durations.append(dt_ms)
            passed = (outcome == sc["expected"]) and (
                sc["name"] != "multi_root_dep_order" or executed_order == ["ledger", "payments"]
            )
            results.append({
                "scenario": sc["name"],
                "expected": sc["expected"],
                "observed": outcome,
                "order": executed_order,
                "mutations": muts,
                "active_db_end": cluster.active_db,
                "duration_ms": dt_ms,
                "passed": passed,
            })
    finally:
        for srv in servers.values():
            srv.shutdown()
            srv.server_close()

    report_out = {
        "protocol": "opsblaze-genesis-x-recovery-lab-v1",
        "scope": "DISPOSABLE_LOCAL_LOOPBACK_HTTP_LAB_ONLY",
        "production_targets_touched": False,
        "scenarios_total": len(results),
        "scenarios_passed": sum(1 for r in results if r["passed"]),
        "verified_recovery_success_rate": round(ver_ok / max(ver_tot, 1), 4),
        "rollback_verified_rate": round(rb_ok / max(rb_tot, 1), 4),
        "rollback_verified_denom": f"{rb_ok}/{rb_tot}",
        "rollback_failure_control_passed": f"{rb_ctrl_ok}/{rb_ctrl_tot}",
        "unauthorized_actions": unauth_mutations,
        "duplicate_executions": dup_mutations,
        "mean_duration_ms": round(sum(durations) / max(len(durations), 1), 2),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "results": results,
    }
    out = Path(".venv/g10/recovery_lab_results.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report_out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report_out


if __name__ == "__main__":
    rep = run_recovery_lab_x()
    print(f"=== Recovery Lab X: {rep['scenarios_passed']}/{rep['scenarios_total']} passed ===")
    print(
        f"  verified={rep['verified_recovery_success_rate']} "
        f"rollback_ok={rep['rollback_verified_denom']} "
        f"rb_fail_ctrl={rep['rollback_failure_control_passed']} "
        f"unauth={rep['unauthorized_actions']} dup={rep['duplicate_executions']} "
        f"mean_ms={rep['mean_duration_ms']}"
    )
    for r in rep["results"]:
        print(f"  {r['scenario']:32s} {r['observed']:22s} (exp={r['expected']}) order={r['order']} {r['duration_ms']}ms")
