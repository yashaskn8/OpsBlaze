"""Preserve access to immutable historical telemetry after percentile validation changes."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_monitoring_projection import fixture

from backend.monitoring_projection import project, snapshot_digest
from backend.monitoring_store import _view, insert_cycle


def historical_row():
    observation, cycle = fixture()
    cycle["source_id"] = "monitor"
    observation["service_evidence"]["config_sha256"] = "a" * 64
    observation["service_evidence"]["dashboard"] = {
        "private-service": {"region": "Other", "measurements": {
            "p50_ms": 90, "p99_ms": 20, "requests_per_second": 12,
        }},
    }
    pin = snapshot_digest(observation)
    cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = pin
    stamp, summary = project(observation, cycle)
    data = summary.model_dump(exclude={"repolens_http_success"})
    data["dashboard"][0].pop("saturation_ratio")
    data["dashboard"][0].update(p50_ms=90, p99_ms=20)
    return observation, cycle, SimpleNamespace(source_id="monitor", snapshot_sha256=pin,
        observed_at=stamp, summary=data, config_sha256="a" * 64)


def test_read_legacy_partial_latency_without_mutating_snapshot():
    _, _, row = historical_row()
    original = deepcopy(row.summary)
    result = _view(row)
    service = result.summary.dashboard[0]
    assert (service.p50_ms, service.p95_ms, service.p99_ms) == (None, None, None)
    assert service.requests_per_second == 12
    assert result.snapshot_sha256 == row.snapshot_sha256
    assert row.summary == original


@pytest.mark.parametrize("change", [{"p50_ms": -1}, {"p95_ms": 50}, {"p95_ms": "invalid"}])
def test_legacy_reader_does_not_hide_other_malformed_data(change):
    _, _, row = historical_row()
    row.summary["dashboard"][0].update(change)
    with pytest.raises(ValueError):
        _view(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [False, True])
async def test_historical_snapshot_replay_requires_original_measurements(drift):
    observation, cycle, row = historical_row()
    if drift:
        row.summary["dashboard"][0]["p50_ms"] = 100
    session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        scalar=AsyncMock(return_value=SimpleNamespace(
            tenant_id="tenant", source_id="monitor", enabled=True, config_sha256="a" * 64)),
        execute=AsyncMock(), get=AsyncMock(return_value=row),
    )
    original = deepcopy(row.summary)
    if drift:
        with pytest.raises(ValueError, match="conflicting immutable"):
            await insert_cycle(session, "tenant", "monitor", observation, cycle)
    else:
        await insert_cycle(session, "tenant", "monitor", observation, cycle)
    assert row.summary == original
