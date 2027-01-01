"""The existential horizon label cannot use unobserved outcomes as negatives."""

from itertools import product

import numpy as np

from backend.investigator.predictive_engine import (
    _evaluate_regime_stream,
    _observed_onset_window,
)


def test_onset_window_all_three_way_combinations():
    for length in range(1, 7):
        for values in product((0, 1, None), repeat=length):
            expected = 1 if 1 in values else (None if None in values else 0)
            assert _observed_onset_window(np.array(values, dtype=float)) == expected
    assert _observed_onset_window(np.array([])) is None


def test_masked_horizon_oracle_matches_integrated_scoring():
    data = np.zeros(80)
    data[[25, 31, 43, 55, 73]] = 1
    data[[26, 29, 33, 44, 51, 56, 64, 75]] = np.nan
    h, start = 4, 20
    kwargs = dict(
        event_threshold=0.5, eval_start=start, period_slots=288, step_minutes=5
    )
    report = _evaluate_regime_stream(data[None, :], [0], h, **kwargs)
    y = [
        int(1 in data[t + 1 : t + h + 1])
        for t in range(start - h, len(data) - h)
        if data[t] == 0
        and (1 in data[t + 1 : t + h + 1] or np.isfinite(data[t + 1 : t + h + 1]).all())
    ]
    for method in report["onset"].values():
        assert method["n"] == len(y)
        assert method["positives"] == sum(y)
    endpoint_count = sum(
        np.isfinite(data[t]) and np.isfinite(data[t + h])
        for t in range(start - h, len(data) - h)
    )
    for method in report["all"].values():
        assert method["n"] == endpoint_count
