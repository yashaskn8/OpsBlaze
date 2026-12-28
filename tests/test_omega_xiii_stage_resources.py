"""Bound-time recovery evidence using blocking in-process read-only handlers, never external tools."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

import pytest

import backend.agent_execution_budget as budgets
import backend.agentic_defense as control
from backend.agent_stage_scheduler import BoundedStageScheduler

NOW = datetime(2026, 3, 4, 12, tzinfo=UTC)


def investigate(plane, budget, **kw):
    return plane.investigate_omega_x(
        tenant="synthetic", events=[], until=NOW, budget=budget, **kw
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"deadline_seconds": float("nan")},
        {"deadline_seconds": float("inf")},
        {"deadline_seconds": False},
        {"max_events": True},
        {"max_concurrency": 0},
        {"max_steps": 65},
        {"max_delegation_depth": 7},
        {"cancelled": "false"},
    ],
)
def test_population_caps_are_finite_and_strict(bad):
    with pytest.raises(ValueError):
        control.ExecutionBudget(**bad)


def test_spent_step_and_retired_budget_cannot_be_reopened():
    b = control.ExecutionBudget(max_steps=1)
    b.consume_step()
    with pytest.raises(control.AgentBudgetExceeded):
        b.consume_step()
    assert b.steps_used == 1
    with pytest.raises(AttributeError):
        b.max_steps = 64
    b.cancelled = True
    with pytest.raises(ValueError):
        b.cancelled = False


def test_pre_cancelled_investigation_keeps_receipt_no_workers_or_effect(monkeypatch):
    def wrong(*args, **kwargs):
        pytest.fail("pre-cancelled investigation enqueued domain work")

    monkeypatch.setattr(control.SHARED_ANALYTICAL_STAGE, "run", wrong)
    b = control.ExecutionBudget(cancelled=True)
    out = investigate(control.AgenticDefenseControlPlane(), b)
    assert b.steps_used == 0
    assert out["execution_accounting"]["status_counts"]["cancelled"] == 19
    assert out["recommendations"] == [] and not out["effect_authorized"]


@pytest.mark.parametrize("mode", ["cancel", "deadline", "tenant_stop"])
def test_stop_returns_while_worker_is_blocked_and_permit_is_not_reused(
    monkeypatch, mode
):
    pool = BoundedStageScheduler(workers=1, capacity=1)
    monkeypatch.setattr(control, "SHARED_ANALYTICAL_STAGE", pool)
    clock = [100.0]
    monkeypatch.setattr(budgets, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    entered, release = Event(), Event()
    original = control.analyze_network_domain

    def local_handler(**args):
        entered.set()
        if not release.wait(15):
            raise RuntimeError("test handler release never received")
        return original(**args)

    monkeypatch.setattr(control, "analyze_network_domain", local_handler)
    b = control.ExecutionBudget(max_steps=64, max_concurrency=1, deadline_seconds=60)
    trail = control.AgentAuditTrail()
    plane = control.AgenticDefenseControlPlane()
    with ThreadPoolExecutor(max_workers=1) as leader:
        f = leader.submit(investigate, plane, b, audit_trail=trail)
        try:
            assert entered.wait(10)
            if mode == "deadline":
                clock[0] += 61.0
            elif mode == "tenant_stop":
                plane.kill_switch.suspended_tenants.add("synthetic")
            else:
                b.cancelled = True
            exc = (
                control.AgentBudgetExceeded
                if mode == "deadline"
                else control.AgentSuspendedError
            )
            with pytest.raises(exc):
                f.result(timeout=5)
            # Still-running code consumes its original permit. A new tenant gets
            # explicit backpressure, rather than another thread or unbounded queue.
            with pytest.raises(control.AgentBudgetExceeded, match="worker capacity"):
                investigate(
                    control.AgenticDefenseControlPlane(),
                    control.ExecutionBudget(max_steps=64, max_concurrency=1),
                )
        finally:
            release.set()
            pool.shutdown()
    assert not any(
        e["agent_role"] == "network_intelligence" and e["status"] == "ok"
        for e in trail.entries
    )
    assert trail.verify_chain()


def test_released_worker_recovers_capacity_and_results_have_stable_keys():
    pool = BoundedStageScheduler(1, 1)
    try:
        kw = {
            "parallelism": 1,
            "check_active": lambda: None,
            "remaining": lambda: 1.0,
            "stopped": Event(),
        }
        assert pool.run({"z": lambda: 2, "a": lambda: 1}, **kw) == {"a": 1, "z": 2}
        assert pool.run({"retry": lambda: 3}, **kw) == {"retry": 3}
    finally:
        pool.shutdown()


def test_workers_do_not_carry_context_from_other_investigations():
    from contextvars import ContextVar

    tenant_marker = ContextVar("test_tenant_marker", default=None)
    pool = BoundedStageScheduler(1, 1)
    try:
        kw = {
            "parallelism": 1,
            "check_active": lambda: None,
            "remaining": lambda: 1.0,
            "stopped": Event(),
        }

        def first():
            tenant_marker.set("tenant-a")
            return tenant_marker.get()

        assert pool.run({"first": first}, **kw)["first"] == "tenant-a"
        assert pool.run({"second": tenant_marker.get}, **kw)["second"] is None
    finally:
        pool.shutdown()


@pytest.mark.asyncio
async def test_authorized_http_investigation_reports_temporary_capacity_unavailability(
    monkeypatch,
):
    from httpx import ASGITransport, AsyncClient

    from backend.agent_stage_scheduler import StageCapacityError
    from backend.api import app
    from backend.settings import Settings, get_settings

    def full(*args, **kwargs):
        raise StageCapacityError("private-saturation-detail")

    monkeypatch.setattr(control.SHARED_ANALYTICAL_STAGE, "run", full)
    monkeypatch.setitem(
        app.dependency_overrides,
        get_settings,
        lambda: Settings(
            database_url="sqlite+aiosqlite:///:memory:",
            local_token="fixture-operator",
            review_token="fixture-review",
            environment="development",
        ),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fixture"
    ) as client:
        resp = await client.post(
            "/v1/security/omega-x/investigate",
            headers={
                "X-OpsBlaze-Token": "fixture-operator",
                "X-Tenant-Id": "fixture-tenant",
            },
            json={
                "as_of": "2026-12-26T12:00:00Z",
                "events": [
                    {
                        "version": 2,
                        "tenant": "fixture-tenant",
                        "event_id": "ordinary-record",
                        "source": "fixture",
                        "asset": "test-service",
                        "kind": "metric",
                        "observed": "2026-12-26T11:59:50Z",
                        "action": "recovery",
                        "outcome": "success",
                    }
                ],
            },
        )
    assert resp.status_code == 503, resp.text
    assert "private-saturation-detail" not in resp.text
