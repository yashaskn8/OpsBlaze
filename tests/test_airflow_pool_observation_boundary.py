"""Pinned-provider, local-only pool roster and measurement contracts."""
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest

from backend import live_collector as collector


def pool(name, queued, running=0, open_slots=0, slots=10):
    return {"name": name, "queued_slots": queued, "running_slots": running,
            "open_slots": open_slots, "slots": slots}


@pytest.mark.parametrize("status,body,expected,lower,action", [
    (503, {}, None, None, None),
    (200, {"pools": [{"name": "a", "running_slots": 0}], "total_entries": 1}, None, None, None),
    (200, {"pools": [pool("a", 3.9, True)], "total_entries": 1}, None, None, None),
    (200, {"pools": [pool("a", 0)], "total_entries": 2}, None, 0, None),
    (200, {"pools": [pool("a", 5), pool("b", -5)], "total_entries": 2}, None, 5, "saturation"),
    (200, {"pools": {}, "total_entries": 0}, None, None, None),
    (200, {"pools": [pool("a", 0)], "total_entries": 1}, 0, 0, "recovery"),
    (200, {"pools": [pool("a", 5, 1, -2)], "total_entries": 1}, 5, 5, "saturation"),
    (200, {"pools": [pool("a", 0, 12, -2), pool("b", 0, 0, 10)], "total_entries": 2}, 0, 0, "saturation"),
    (200, {"pools": [pool("a", 0, 12, -2)], "total_entries": 2}, None, 0, "saturation"),
    (200, {"pools": [pool("a", 0)]}, None, 0, None),
    (200, {"pools": [pool("a", 3), pool("a", 3)], "total_entries": 2}, None, None, None),
    (200, {"pools": [], "total_entries": 0}, 0, 0, "recovery"),
    (200, {"pools": [pool("a", 5, 0, "Infinity", -1)], "total_entries": 1}, 5, 5, "saturation"),
])
@pytest.mark.asyncio
async def test_pool_snapshot_does_not_manufacture_recovery(monkeypatch, status, body, expected, lower, action):
    def respond(req):
        if req.url.path == "/health":
            return httpx.Response(200, json={"metadatabase": {"status": "healthy"}, "scheduler": {"status": "healthy"}})
        if req.url.path == "/api/v1/pools":
            return httpx.Response(status, json=body)
        return httpx.Response(200, json={"dag_runs": []})
    @asynccontextmanager
    async def mock_client(**kwargs):
        async with httpx.AsyncClient(base_url="http://local.invalid", transport=httpx.MockTransport(respond), trust_env=False) as client:
            yield client
    monkeypatch.setattr(collector, "_collector_http_client", mock_client)
    events, snap = await collector.collect_airflow_api_observations(
        "http://local.invalid", tenant="t", source="s", state=collector.CollectorState(),
        max_retries=0, now=datetime(2026, 12, 28, tzinfo=UTC))
    assert snap["queued_tasks"] == expected
    assert snap["queued_slots_observed_lower_bound"] == lower
    worker = [e for e in events if e.asset == "airflow-worker"]
    assert [e.action for e in worker] == ([action] if action else [])
    if worker:
        assert worker[0].queue_depth == expected  # partial lower bound is not a measured total


def test_open_slots_are_signed_and_unbounded_capacity_is_not_a_number():
    a = collector._airflow_pool_snapshot({"pools": [pool("a", 0, 12, -2)], "total_entries": 1})
    assert a["open_slots"] == -2 and a["running_tasks"] == 12 and a["pool_overcommit_observed"]
    assert collector._airflow_pool_snapshot(None)["pool_capacity_unbounded"] is None
    b = collector._airflow_pool_snapshot({"pools": [pool("a", 5, 0, "Infinity", -1)], "total_entries": 1})
    assert b["open_slots"] is None and b["pool_capacity_unbounded"] and b["queued_tasks"] == 5
