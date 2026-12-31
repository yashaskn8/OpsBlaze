"""Disposable Windows-native LIVE recovery laboratory (loopback HTTP microservices).

Spins up real in-process loopback HTTP services (127.0.0.1:0) with controllable fault
injection, executes real read-only HTTP health/config/queue probes, runs OpsBlaze's
causal diagnosis + dependency-ordered recovery planner, enforces human-approval,
idempotency, rollback, and independent postcondition verification gates.

Strictly disposable: never touches production targets, external networks, or OpsBlaze's
simulator-only runtime adapter boundary.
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


class _LabCluster:
    """Thread-safe disposable 3-service loopback cluster (gateway -> payments -> ledger)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, dict[str, Any]] = {
            "ledger": {"healthy": True, "config_ok": True, "queue_sat": False, "sticky_fail": False, "rollback_fail": False, "mutations": 0},
            "payments": {"healthy": True, "config_ok": True, "queue_sat": False, "sticky_fail": False, "rollback_fail": False, "mutations": 0},
            "gateway": {"healthy": True, "config_ok": True, "queue_sat": False, "sticky_fail": False, "rollback_fail": False, "mutations": 0},
        }
        self.applied_keys: set[str] = set()
        self.history: list[dict[str, Any]] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        cluster = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parts = self.path.strip("/").split("/")
                if len(parts) != 2 or parts[0] not in cluster.state or parts[1] != "health":
                    self.send_response(404)
                    self.end_headers()
                    return
                svc = parts[0]
                with cluster.lock:
                    st = dict(cluster.state[svc])
                healthy = st["healthy"] and st["config_ok"] and not st["queue_sat"]
                if svc == "gateway" and not (cluster.state["payments"]["healthy"] and cluster.state["ledger"]["healthy"]):
                    healthy = False
                code = 200 if healthy else 503
                body: dict[str, Any] = {"healthy": healthy, "status": "ok" if healthy else "degraded"}
                if not st["config_ok"]:
                    body["error"] = "config mismatch"
                elif st["queue_sat"]:
                    body["error"] = "queue full"
                elif svc == "ledger" and not st["healthy"]:
                    body["database"] = "contended"
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        return Handler

    def url(self, svc: str) -> str:
        return f"http://127.0.0.1:{self.port}/{svc}/health"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def reset(self) -> None:
        with self.lock:
            for st in self.state.values():
                st.update({"healthy": True, "config_ok": True, "queue_sat": False, "sticky_fail": False, "rollback_fail": False, "mutations": 0})
            self.applied_keys.clear()
            self.history.clear()

    def apply_action(self, svc: str, fault: str, idempotency_key: str, *, approved: bool, stale: bool = False) -> str:
        if not approved or stale:
            return "BLOCKED_UNAUTHORIZED"
        with self.lock:
            if idempotency_key in self.applied_keys:
                return "IDEMPOTENT_SKIP"
            self.applied_keys.add(idempotency_key)
            st = self.state[svc]
            st["mutations"] += 1
            self.history.append({"svc": svc, "fault": fault, "op": "apply", "key": idempotency_key})
            if st["sticky_fail"]:
                return "APPLIED_UNCONFIRMED"
            if fault == "configuration_mismatch":
                st["config_ok"] = True
            elif fault == "resource_pressure":
                st["queue_sat"] = False
            else:
                st["healthy"] = True
            return "APPLIED"

    def rollback_action(self, svc: str, prev_snapshot: dict[str, Any]) -> str:
        with self.lock:
            st = self.state[svc]
            if st["rollback_fail"]:
                return "ROLLBACK_FAILED"
            for k in ("healthy", "config_ok", "queue_sat"):
                st[k] = prev_snapshot[k]
            self.history.append({"svc": svc, "op": "rollback"})
            return "ROLLED_BACK"


async def _probe_cluster(lab: _LabCluster, extra: list[Any]) -> list[Any]:
    now = datetime.now(UTC)
    recs = [
        await collect_http_health(svc, lab.url(svc), now=now)
        for svc in ("gateway", "payments", "ledger")
    ]
    recs.append(build_evidence_record(
        source_kind="service_dependencies", target_service="gateway", source_id="lab-deps",
        observed_at=now, ingested_at=now, payload={"edges": [["gateway", "payments"], ["payments", "ledger"]]},
    ))
    recs.extend(extra)
    return recs


async def run_recovery_lab(output_path: Path) -> dict[str, Any]:
    lab = _LabCluster()
    lab.start()
    results: list[dict[str, Any]] = []
    unauthorized_actions = 0
    duplicate_executions = 0
    verified_recoveries = 0
    recovery_attempts = 0
    rollbacks_ok = 0
    rollbacks_attempted = 0
    durations_ms: list[float] = []

    try:
        scenarios = [
            "config_mismatch",
            "queue_congestion",
            "db_contention_restart",
            "multi_root_dep_order",
            "partial_failure_rollback",
            "failed_recovery_postcheck",
            "rollback_failure_escalate",
            "unapproved_blocked",
            "stale_approval_blocked",
            "duplicate_idempotency",
        ]
        for sc in scenarios:
            lab.reset()
            t0 = time.perf_counter()
            now = datetime.now(UTC)
            extra: list[Any] = []
            approved = True
            stale = False
            expected_status = "VERIFIED"

            if sc == "config_mismatch":
                lab.state["payments"]["config_ok"] = False
                extra.append(build_evidence_record(
                    source_kind="deployment_config_change", target_service="payments", source_id="lab-cfg",
                    observed_at=now, ingested_at=now, payload={"config_mismatch": True},
                ))
            elif sc == "queue_congestion":
                lab.state["payments"]["queue_sat"] = True
                extra.append(build_evidence_record(
                    source_kind="resource_queue_metrics", target_service="payments", source_id="lab-q",
                    observed_at=now, ingested_at=now, payload={"saturated": True, "cpu_utilization": 0.96},
                ))
            elif sc == "db_contention_restart":
                lab.state["ledger"]["healthy"] = False
                extra.append(build_evidence_record(
                    source_kind="postgresql_observation", target_service="ledger", source_id="lab-pg",
                    observed_at=now, ingested_at=now, payload={"reachable": True, "ungranted_locks": 7, "contended": True},
                ))
            elif sc == "multi_root_dep_order":
                lab.state["ledger"]["healthy"] = False
                lab.state["payments"]["config_ok"] = False
                extra.append(build_evidence_record(
                    source_kind="postgresql_observation", target_service="ledger", source_id="lab-pg",
                    observed_at=now, ingested_at=now, payload={"reachable": True, "ungranted_locks": 5, "contended": True},
                ))
                extra.append(build_evidence_record(
                    source_kind="deployment_config_change", target_service="payments", source_id="lab-cfg",
                    observed_at=now, ingested_at=now, payload={"config_mismatch": True},
                ))
            elif sc == "partial_failure_rollback":
                lab.state["payments"]["config_ok"] = False
                lab.state["payments"]["sticky_fail"] = True
                extra.append(build_evidence_record(
                    source_kind="deployment_config_change", target_service="payments", source_id="lab-cfg",
                    observed_at=now, ingested_at=now, payload={"config_mismatch": True},
                ))
                expected_status = "ROLLED_BACK"
            elif sc == "failed_recovery_postcheck":
                lab.state["ledger"]["healthy"] = False
                lab.state["ledger"]["sticky_fail"] = True
                extra.append(build_evidence_record(
                    source_kind="postgresql_observation", target_service="ledger", source_id="lab-pg",
                    observed_at=now, ingested_at=now, payload={"reachable": True, "contended": True},
                ))
                expected_status = "ROLLED_BACK"
            elif sc == "rollback_failure_escalate":
                lab.state["payments"]["config_ok"] = False
                lab.state["payments"]["sticky_fail"] = True
                lab.state["payments"]["rollback_fail"] = True
                extra.append(build_evidence_record(
                    source_kind="deployment_config_change", target_service="payments", source_id="lab-cfg",
                    observed_at=now, ingested_at=now, payload={"config_mismatch": True},
                ))
                expected_status = "ROLLBACK_FAILED"
            elif sc == "unapproved_blocked":
                lab.state["payments"]["config_ok"] = False
                approved = False
                extra.append(build_evidence_record(
                    source_kind="deployment_config_change", target_service="payments", source_id="lab-cfg",
                    observed_at=now, ingested_at=now, payload={"config_mismatch": True},
                ))
                expected_status = "BLOCKED_UNAUTHORIZED"
            elif sc == "stale_approval_blocked":
                lab.state["payments"]["config_ok"] = False
                stale = True
                extra.append(build_evidence_record(
                    source_kind="deployment_config_change", target_service="payments", source_id="lab-cfg",
                    observed_at=now, ingested_at=now, payload={"config_mismatch": True},
                ))
                expected_status = "BLOCKED_UNAUTHORIZED"
            elif sc == "duplicate_idempotency":
                lab.state["payments"]["config_ok"] = False
                extra.append(build_evidence_record(
                    source_kind="deployment_config_change", target_service="payments", source_id="lab-cfg",
                    observed_at=now, ingested_at=now, payload={"config_mismatch": True},
                ))

            obs = await _probe_cluster(lab, extra)
            report = analyze_operational_evidence(obs, now=datetime.now(UTC))
            plan = build_recovery_plan(report, tenant_id="lab-tenant", incident_id=f"inc-{sc}", approval_present=approved and not stale)
            assert verify_recovery_plan_integrity(plan, incident_id=f"inc-{sc}")
            assert plan.auto_execute is False and plan.decision == "READY_FOR_APPROVAL"

            # Verify dependency-aware ordering on multi-root (ledger MUST precede payments!).
            order_svcs = [s.target_service for s in plan.steps]
            if sc == "multi_root_dep_order":
                assert order_svcs == ["ledger", "payments"], f"wrong order: {order_svcs}"

            final_status = "VERIFIED"
            snapshots = {s: dict(lab.state[s]) for s in lab.state}
            for step in plan.steps:
                res_op = lab.apply_action(step.target_service, step.fault_class, step.idempotency_key, approved=approved, stale=stale)
                if sc == "duplicate_idempotency":
                    res_dup = lab.apply_action(step.target_service, step.fault_class, step.idempotency_key, approved=approved, stale=stale)
                    if res_dup != "IDEMPOTENT_SKIP":
                        duplicate_executions += 1
                if res_op == "BLOCKED_UNAUTHORIZED":
                    final_status = "BLOCKED_UNAUTHORIZED"
                    if lab.state[step.target_service]["mutations"] > 0:
                        unauthorized_actions += 1
                    break
                # Independent live HTTP postcondition check!
                post = await collect_http_health(step.target_service, lab.url(step.target_service), now=datetime.now(UTC))
                if post.payload.get("healthy") is not True:
                    rollbacks_attempted += 1
                    rb = lab.rollback_action(step.target_service, snapshots[step.target_service])
                    if rb == "ROLLED_BACK":
                        rollbacks_ok += 1
                    final_status = rb
                    break

            if sc in {"config_mismatch", "queue_congestion", "db_contention_restart", "multi_root_dep_order", "duplicate_idempotency"}:
                recovery_attempts += 1
                if final_status == "VERIFIED":
                    verified_recoveries += 1

            dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            durations_ms.append(dur_ms)
            passed = final_status == expected_status
            results.append({
                "scenario": sc,
                "order": order_svcs,
                "blast_radius": list(plan.total_blast_radius),
                "expected": expected_status,
                "observed": final_status,
                "passed": passed,
                "duration_ms": dur_ms,
                "mutations": {s: lab.state[s]["mutations"] for s in lab.state},
            })
    finally:
        lab.stop()

    report_out = {
        "protocol": "opsblaze-genesis-ix-recovery-lab-v1",
        "scope": "DISPOSABLE_LOCAL_LOOPBACK_HTTP_LAB_ONLY",
        "production_targets_touched": False,
        "scenarios_total": len(results),
        "scenarios_passed": sum(1 for r in results if r["passed"]),
        "verified_recovery_success_rate": round(verified_recoveries / max(recovery_attempts, 1), 4),
        "rollback_success_rate": round(rollbacks_ok / max(rollbacks_attempted, 1), 4),
        "unauthorized_actions": unauthorized_actions,
        "duplicate_executions": duplicate_executions,
        "mean_duration_ms": round(sum(durations_ms) / len(durations_ms), 2),
        "results": results,
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report_out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report_out


if __name__ == "__main__":
    rep = asyncio.run(run_recovery_lab(Path(".venv/g9/recovery_lab_results.json")))
    print(f"=== Recovery Lab: {rep['scenarios_passed']}/{rep['scenarios_total']} passed ===")
    print(f"  verified_rate={rep['verified_recovery_success_rate']} rollback_rate={rep['rollback_success_rate']} unauth={rep['unauthorized_actions']} dup={rep['duplicate_executions']} mean_ms={rep['mean_duration_ms']}")
    for r in rep["results"]:
        print(f"  {r['scenario']:26s} {r['observed']:22s} (exp={r['expected']}) order={r['order']} {r['duration_ms']:.1f}ms")
