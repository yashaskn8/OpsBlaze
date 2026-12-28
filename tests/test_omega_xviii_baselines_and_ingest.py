"""TITAN OMEGA XVIII W5: Behavioral tests for RCA research baselines & security ingest."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from backend.evaluation.rca_research_baselines import (
    baro_repro,
    circa_repro,
    microrank_repro,
    microrca_repro,
    pdiagnose_repro,
    rcd_repro,
    torai_repro,
    tracerca_repro,
)
from backend.security_ingest import (
    BackpressureError,
    FairTenantScheduler,
    IngestMetrics,
    _check_quotas,
)


def test_rca_research_baselines_localize_injected_fault_without_hardcoding():
    candidates = ["frontend", "checkout", "payments"]
    pre_flat = [10.0, 10.2, 9.9, 10.1, 10.0, 9.8, 10.1, 10.0]
    post_ok = [10.1, 9.9, 10.2, 10.0, 9.9, 10.1, 10.0, 10.0]
    post_spike = [55.0, 58.0, 62.0, 59.0, 60.0, 63.0, 61.0, 58.0]
    post_mild = [14.0, 14.5, 13.8, 14.2, 14.0, 14.1, 13.9, 14.3]
    series = {
        "frontend_latency": (pre_flat, post_ok),
        "checkout_latency": (pre_flat, post_mild),
        "payments_latency": (pre_flat, post_spike),
        "frontend_cpu_0": (pre_flat, post_ok),
        "checkout_cpu_0": (pre_flat, post_mild),
        "payments_cpu_0": (pre_flat, post_spike),
    }
    edges = [["frontend", "checkout"], ["checkout", "payments"]]
    log_v2 = {
        "payments": {"novel_err_idf_score": 8.0, "anomalous_error_surge": True},
        "checkout": {"novel_err_idf_score": 0.2},
    }
    trace_v2 = {
        "service_stats": {
            "frontend": {"post_spans": 50, "post_errors": 2, "pre_p90_us": 1000, "post_p90_us": 1200},
            "checkout": {"post_spans": 50, "post_errors": 5, "pre_p90_us": 1000, "post_p90_us": 2000},
            "payments": {
                "post_spans": 50, "post_errors": 35, "local_leaf_post_errors": 30,
                "pre_p90_us": 1000, "post_p90_us": 9000,
                "pre_self_p90_us": 500, "post_self_p90_us": 8000,
                "novel_ops_idf_score": 5.0, "max_op_self_lat_ratio": 10.0,
            },
        }
    }

    assert baro_repro(candidates, series)[0] == "payments"
    assert microrca_repro(candidates, series, edges)[0] == "payments"
    assert circa_repro(candidates, series, edges)[0] == "payments"
    assert microrank_repro(candidates, trace_v2)[0] == "payments"
    assert torai_repro(candidates, series, log_v2, trace_v2)[0] == "payments"
    assert rcd_repro(candidates, series)[0] == "payments"
    assert tracerca_repro(candidates, trace_v2)[0] == "payments"
    assert pdiagnose_repro(candidates, series, log_v2, trace_v2)[0] == "payments"

    # Degenerate empty inputs stay deterministic and never raise
    assert baro_repro(candidates, {}) == sorted(candidates)
    assert microrca_repro(candidates, {}, []) == sorted(candidates)
    assert circa_repro(candidates, {}, []) == sorted(candidates)
    assert microrank_repro(candidates, None) == sorted(candidates)
    assert torai_repro(candidates, {}, None, None) == sorted(candidates)
    assert rcd_repro(candidates, {}) == sorted(candidates)
    assert tracerca_repro(candidates, None) == sorted(candidates)
    assert pdiagnose_repro(candidates, {}, None, None) == sorted(candidates)


def test_ingest_metrics_and_fair_tenant_scheduler_backpressure():
    m = IngestMetrics()
    assert m.snapshot()["p50_ms"] is None
    for lat in (1.0, 2.0, 5.0, 10.0):
        m.record(accepted=2, replayed=1, late=0, elapsed_ms=lat)
    snap = m.snapshot()
    assert snap["accepted_events"] == 8
    assert snap["replayed_events"] == 4
    assert snap["p50_ms"] is not None and snap["p99_ms"] >= snap["p50_ms"]

    with pytest.raises(ValueError, match="bounds"):
        FairTenantScheduler(max_queue_per_tenant=0)
    sched = FairTenantScheduler(max_queue_per_tenant=2, max_total_queued=3)
    sched.enqueue("a", 1)
    sched.enqueue("a", 2)
    with pytest.raises(BackpressureError, match="tenant queue full"):
        sched.enqueue("a", 3)
    sched.enqueue("b", 10)
    with pytest.raises(BackpressureError, match="global scheduler queue full"):
        sched.enqueue("c", 99)
    assert sched.depth() == 3 and sched.depth("a") == 2 and sched.depth("missing") == 0
    assert sched.dequeue() == ("a", 1)
    assert sched.dequeue() == ("b", 10)
    assert sched.dequeue() == ("a", 2)
    assert sched.dequeue() is None


@pytest.mark.asyncio
async def test_ingest_quota_checks_fail_closed_and_tolerate_missing_table():
    now = datetime.now(UTC)
    conn = SimpleNamespace(
        fetchrow=AsyncMock(side_effect=asyncpg.UndefinedTableError("missing")),
        fetchval=AsyncMock(return_value=0),
    )
    # Missing quota table returns silently (backward-compatible)
    await _check_quotas(conn, "t1", 1, 100, now)

    conn.fetchrow = AsyncMock(return_value=None)
    await _check_quotas(conn, "t1", 1, 100, now)

    # Event storage quota exceeded
    conn.fetchrow = AsyncMock(side_effect=[
        {"max_events": 10, "max_bytes": 1000, "max_events_per_minute": 10},
        {"cnt": 9, "sz": 100},
    ])
    with pytest.raises(BackpressureError, match="event storage quota"):
        await _check_quotas(conn, "t1", 2, 50, now)

    # Byte storage quota exceeded
    conn.fetchrow = AsyncMock(side_effect=[
        {"max_events": 100, "max_bytes": 200, "max_events_per_minute": 10},
        {"cnt": 5, "sz": 180},
    ])
    with pytest.raises(BackpressureError, match="byte storage quota"):
        await _check_quotas(conn, "t1", 1, 50, now)

    # Rate quota exceeded
    conn.fetchrow = AsyncMock(side_effect=[
        {"max_events": 100, "max_bytes": 10000, "max_events_per_minute": 5},
        {"cnt": 5, "sz": 100},
    ])
    conn.fetchval = AsyncMock(return_value=4)
    with pytest.raises(BackpressureError, match="rate quota"):
        await _check_quotas(conn, "t1", 2, 50, now + timedelta(seconds=1))
