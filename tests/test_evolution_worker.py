from types import SimpleNamespace

import pytest
from temporalio.client import ScheduleOverlapPolicy

from backend.workers.evolution import daily_schedule, require_lab


def settings(**changes):
    values = {"environment": "development", "ai_advisory_enabled": False,
              "temporal_namespace": "opsblaze-evolution-lab"}
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.mark.parametrize("changes", [
    {"environment": "production"}, {"ai_advisory_enabled": True},
    {"temporal_namespace": "default"},
])
def test_lab_only(changes):
    with pytest.raises(ValueError):
        require_lab(settings(**changes))


def test_schedule_starts_paused_and_does_not_overlap():
    require_lab(settings())
    schedule = daily_schedule()
    assert schedule.state.paused is True
    assert schedule.policy.overlap == ScheduleOverlapPolicy.SKIP
    assert schedule.policy.pause_on_failure is True
