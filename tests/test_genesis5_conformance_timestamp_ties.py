"""No latest qualification selected merely by lexical random UUID."""
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from backend.adapters.conformance import (REQUIRED_SCENARIOS, RETENTION_SECONDS, SUITE_VERSION,
                                         current_simulator_is_conformant, simulator_digest)
from backend.models import AdapterConformanceRun


def item(index, now, *, state="LAB_PASS"):
    return AdapterConformanceRun(id=UUID(int=index), adapter_id="simulator-v1",
        code_digest=simulator_digest(), suite_version=SUITE_VERSION, retention_seconds=RETENTION_SECONDS,
        results=[{"scenario": x, "passed": True} for x in sorted(REQUIRED_SCENARIOS)],
        state=state, created_at=now)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ("pass-first-conflict", "fail-first-conflict", "equivalent", "prior-failed"))
async def test_latest_same_clock_conformance_uses_entire_bounded_tied_set(sessions_fixture, shape):
    stamp = datetime.now(UTC)
    if shape == "pass-first-conflict":
        rows = [item(1, stamp), item(2, stamp, state="LAB_FAIL")]
    elif shape == "fail-first-conflict":
        rows = [item(1, stamp, state="LAB_FAIL"), item(2, stamp)]
    elif shape == "equivalent":
        rows = [item(1, stamp), item(2, stamp)]
    else:
        rows = [item(1, stamp-timedelta(seconds=1), state="LAB_FAIL"), item(2, stamp)]
    # Persist a genuinely equal-time collision, not Python mock ordering.
    async with sessions_fixture.begin() as db:
        db.add_all(rows)
    async with sessions_fixture() as db:
        assert await current_simulator_is_conformant(db) is (shape in {"equivalent", "prior-failed"})


@pytest.mark.asyncio
async def test_excess_same_clock_qualification_rows_abstain(sessions_fixture):
    stamp=datetime.now(UTC)
    async with sessions_fixture.begin() as db:
        db.add_all([item(i+1,stamp) for i in range(65)])
    async with sessions_fixture() as db:
        assert await current_simulator_is_conformant(db) is False
