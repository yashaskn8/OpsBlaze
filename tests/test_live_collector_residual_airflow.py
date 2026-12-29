"""Additional owned collector output and lifecycle contracts; no external I/O."""

from __future__ import annotations

import httpx
import pytest

import backend.live_collector as c
from tests.test_live_collector_defensive_contracts import BASE, NOW, mock_http


@pytest.mark.asyncio
async def test_airflow_malformed_run_does_not_hide_valid_completed_runs_and_retries(
    monkeypatch,
):
    mock_http(
        monkeypatch,
        {
            "/health": (
                200,
                {
                    "metadatabase": {"status": "healthy"},
                    "scheduler": {"status": "healthy"},
                },
            ),
            "/api/v1/dags/~/dagRuns": (
                200,
                {
                    "dag_runs": [
                        None,
                        {"dag_id": "dag", "dag_run_id": "r", "state": "success"},
                        {"dag_id": "other", "dag_run_id": "r2", "state": "failed"},
                    ]
                },
            ),
            "/api/v1/dags/dag/dagRuns/r/taskInstances": (
                200,
                {
                    "task_instances": [
                        None,
                        {
                            "task_id": "first",
                            "try_number": "malformed",
                            "state": "success",
                        },
                        {"task_id": "second", "try_number": 1, "state": "success"},
                        {"task_id": "actual", "try_number": 2, "state": "success"},
                    ]
                },
            ),
        },
    )
    events, snap = await c.collect_airflow_api_observations(
        BASE, tenant="t", source="af", state=c.CollectorState(), max_retries=0, now=NOW
    )
    assert snap["failed_runs"] == 1 and snap["success_runs"] == 1
    assert snap["retried_tasks"] == 1
    assert len([e for e in events if e.asset == "airflow-worker"]) == 3
    assert next(e for e in events if e.queue_depth == 2).outcome == "success"


@pytest.mark.asyncio
async def test_airflow_transient_task_probe_retries_later_without_duplicate_completed_run(
    monkeypatch,
):
    calls = 0

    def task_instances(_req):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("owned transient task query timeout")
        return httpx.Response(
            200,
            json={
                "task_instances": [
                    {"task_id": "r", "try_number": 3, "state": "success",
                     "dag_id": "dag", "dag_run_id": "r", "map_index": -1}
                ],
                "total_entries": 1,
            },
        )

    mock_http(
        monkeypatch,
        {
            "/health": (
                200,
                {
                    "metadatabase": {"status": "healthy"},
                    "scheduler": {"status": "healthy"},
                },
            ),
            "/api/v1/pools": (200, {"pools": []}),
            "/api/v1/dags/~/dagRuns": (
                200,
                {
                    "dag_runs": [
                        {"dag_id": "dag", "dag_run_id": "r", "state": "success"}
                    ]
                },
            ),
            "/api/v1/dags/dag/dagRuns/r/taskInstances": task_instances,
        },
    )
    state = c.CollectorState()
    kw = {"tenant": "t", "source": "af", "state": state, "max_retries": 0, "now": NOW}
    first, _ = await c.collect_airflow_api_observations(BASE, **kw)
    second, snap = await c.collect_airflow_api_observations(BASE, **kw)
    third, _ = await c.collect_airflow_api_observations(BASE, **kw)
    assert calls == 2
    completed = [
        e for e in first if e.asset == "airflow-worker" and e.queue_depth is None
    ]
    assert len(completed) == 1 and all(
        e.event_id != completed[0].event_id for e in second + third
    )
    assert (
        snap["retried_tasks"] == 1
        and len([e for e in second if e.queue_depth == 3]) == 1
    )
    assert not any(e.queue_depth == 3 for e in third)
