"""Verify cooperative stop while a real read-only investigation has one locally blocked handler."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
from threading import Event, Thread
import time
from unittest.mock import patch

import backend.agentic_defense as runtime

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)


def probe(mode: str) -> dict:
    plane = runtime.AgenticDefenseControlPlane()
    budget = runtime.ExecutionBudget(
        max_steps=64, max_concurrency=1, deadline_seconds=120
    )
    audit = runtime.AgentAuditTrail()
    start, release, done = Event(), Event(), Event()
    original = runtime.analyze_network_domain
    outcome = {}

    def blocked(**kwargs):
        start.set()
        if not release.wait(30):
            raise RuntimeError("local probe did not release dedicated worker")
        return original(**kwargs)

    def send():
        try:
            value = plane.investigate_omega_x(
                tenant="probe", events=[], until=NOW, budget=budget, audit_trail=audit
            )
            outcome["result"] = "returned"
            outcome["effect_authorized"] = value["effect_authorized"]
        except Exception as exc:
            outcome["result"] = type(exc).__name__
        finally:
            done.set()

    with patch.object(runtime, "analyze_network_domain", blocked):
        t = Thread(target=send, daemon=True)
        t.start()
        try:
            if not start.wait(30):
                raise RuntimeError("network reader was not invoked")
            before = time.monotonic()
            if mode == "tenant_stop":
                plane.kill_switch.suspended_tenants.add("probe")
            elif mode == "cancel":
                budget.cancelled = True
            else:
                raise ValueError("unknown probe mode")
            returned = done.wait(2)
            observed = round(1000 * (time.monotonic() - before), 3)
        finally:
            release.set()
            t.join(timeout=30)
        if t.is_alive():
            raise RuntimeError("timed out waiting for released caller")
    # Normal recovery is an actual second investigation on a separate tenant.
    recovered = plane.investigate_omega_x(
        tenant="other",
        events=[],
        until=NOW,
        budget=runtime.ExecutionBudget(
            max_concurrency=1, max_steps=64, deadline_seconds=120
        ),
    )
    return {
        "mode": mode,
        "before_worker_release": returned,
        "observed_time_ms_or_2s_censor": observed,
        "result": outcome,
        "audit_chain_valid": audit.verify_chain(),
        "stopped_handler_ok_audit": any(
            e["agent_role"] == "network_intelligence" and e["status"] == "ok"
            for e in audit.entries
        ),
        "recovery_agents_invoked": recovered["agents_invoked"],
        "recovery_effect_authorized": recovered["effect_authorized"],
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    rows = [probe(mode) for mode in ("cancel", "tenant_stop")]
    args.out.write_text(json.dumps(rows, sort_keys=True, indent=2) + "\n")
    print(json.dumps(rows))
