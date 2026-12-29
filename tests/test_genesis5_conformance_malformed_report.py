"""Local qualification receipts: structurally malformed reports are not approval."""
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend.adapters.conformance import (REQUIRED_SCENARIOS, RETENTION_SECONDS, SUITE_VERSION,
                                          complete_report, current_simulator_is_conformant, simulator_digest)
from backend.models import AdapterConformanceRun


def good():
    return [{"scenario": n, "passed": True} for n in sorted(REQUIRED_SCENARIOS)]


@pytest.mark.parametrize("kind", ("null","dict","list_element","nonhashable","bool_scenario","duplicate","truthy_pass"))
def test_invalid_qualification_shape_has_no_authority(kind):
    valid = good()
    assert complete_report(valid)
    variants = {
        "null": None,
        "dict": {str(i): x for i,x in enumerate(valid)},
        "list_element": [*valid[:-1], None],
        "nonhashable": [*valid[:-1], {"scenario":["not a scenario"], "passed":True}],
        "bool_scenario": [*valid[:-1], {"scenario":True, "passed":True}],
        "duplicate": [*valid[:-1], valid[0]],
        "truthy_pass": [*valid[:-1], {"scenario":valid[-1]["scenario"],"passed":1}],
    }
    assert complete_report(variants[kind]) is False


@pytest.mark.asyncio
async def test_latest_corrupt_report_with_passing_envelope_not_qualified(sessions_fixture):
    bad=[*good()[:-1], {"scenario":[],"passed":True}]
    async with sessions_fixture.begin() as db:
        db.add(AdapterConformanceRun(id=uuid4(),adapter_id="simulator-v1",code_digest=simulator_digest(),
                                     suite_version=SUITE_VERSION,retention_seconds=RETENTION_SECONDS,
                                     results=bad,state="LAB_PASS",created_at=datetime.now(UTC)))
    async with sessions_fixture() as db:
        assert await current_simulator_is_conformant(db) is False
