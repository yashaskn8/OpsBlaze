"""Event probability targets must remain anchored to the current calendar end."""
from backend.investigator.predictive_engine import forecast_event_risk
import pytest


def _persistence_at_lag(values, threshold, lag):
    first = next(i for i, value in enumerate(values) if value is not None)
    events = [None if value is None else int(value >= threshold) for value in values[first:]]
    scored = [(a, b) for t, a in enumerate(events)
              if a is not None and t + lag < len(events) and t + lag >= 12
              and (b := events[t + lag]) is not None]
    return len(scored), round(sum(a != b for a, b in scored) / len(scored), 5)


@pytest.mark.parametrize("gap", [1, 4, 11])
def test_event_risk_trailing_gap_uses_future_target_lag(gap):
    # Disclosed GENESIS VIII drift fixture, with known elapsed unobserved slots.
    prefix = [0.01] * 80 + [0.35] * 60
    values = [None, None] + prefix + [None] * gap
    result = forecast_event_risk(values, event_threshold=0.1, horizons=(1, 3, 6))
    assert result["last_observation_age_steps"] == gap
    assert result["observed_points"] == len(prefix)
    for requested in (1, 3, 6):
        lag = requested + gap
        report = result["horizons"][f"{requested * 300}s"]
        # An ordinary dense forecast at the full elapsed lag is exactly the
        # same target, conditioned on exactly the same last observation.
        dense = forecast_event_risk(prefix, event_threshold=0.1, horizons=(lag,))["horizons"][f"{lag * 300}s"]
        assert report["steps"] == requested
        assert report["horizon_seconds"] == requested * 300
        assert report["effective_steps_from_last_observation"] == lag
        for field in ("selected_method", "event_probability", "brier_by_method",
                      "scored_origins", "drift_events", "calibrated"):
            assert report[field] == dense[field]
        n, persistence = _persistence_at_lag(values, 0.1, lag)
        assert report["scored_origins"] == n
        assert report["brier_by_method"]["persistence"] == persistence


def test_event_risk_internal_gaps_remain_unknown_and_trailing_lag_is_exact():
    prefix = [None] * 3 + ([0.01, None, 0.35, 0.01, 0.35, None, 0.01] * 18)
    result = forecast_event_risk(prefix + [None] * 4, event_threshold=.1, step_seconds=60, horizons=(2,))
    report = result["horizons"]["120s"]
    n, persistence = _persistence_at_lag(prefix, .1, 6)
    assert report["effective_steps_from_last_observation"] == 6
    assert report["scored_origins"] == n
    assert report["brier_by_method"]["persistence"] == persistence


def test_event_risk_outside_qualified_elapsed_horizon_abstains():
    prefix = [0.01] * 80 + [0.35] * 60
    partial = forecast_event_risk(prefix + [None] * 23, event_threshold=.1, horizons=(1, 2, 3, 1))
    assert partial["unscored_horizons"] == [2, 3]
    assert set(partial["horizons"]) == {"300s"}
    assert partial["horizons"]["300s"]["effective_steps_from_last_observation"] == 24
    unsupported = forecast_event_risk(prefix + [None] * 24, event_threshold=.1, horizons=(1,3))
    assert unsupported["state"] == "insufficient_data"
    assert unsupported["last_observation_age_steps"] == 24
    assert unsupported["horizons"] == {}
    assert unsupported["unscored_horizons"] == [1,3]
    assert not unsupported["promotion_eligible"]


def test_event_risk_dense_horizon_and_no_observations():
    dense = forecast_event_risk([0.1,0.2]*40,event_threshold=.15,horizons=(1,3))
    assert dense["last_observation_age_steps"] == 0
    assert [r["effective_steps_from_last_observation"] for r in dense["horizons"].values()] == [1,3]
    assert dense["unscored_horizons"] == []
    missing = forecast_event_risk([None]*40,event_threshold=.15,horizons=(1,3))
    assert missing["state"]=="insufficient_data"
    assert missing["last_observation_age_steps"] is None
    assert missing["unscored_horizons"]==[1,3]
