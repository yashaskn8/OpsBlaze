"""A controlled post-spike arithmetic witness, not held forecast accuracy."""
import math

import pytest

from backend.evaluation.direct_forecast_guard import forecast_guarded_direct


@pytest.mark.parametrize("n", [214, 222])
def test_evicted_extreme_outlier_cannot_corrupt_current_paired_error_gate(n):
    pattern = [0., 1., 8., 5., 3., 1., 0., 4.]
    history = (pattern * 40)[:n]
    history[150] = 1e90  # accepted numeric scale, extinct from both paired blocks
    # Independent exact sums, not any internal running accumulator. Each
    # block contains twelve matured daily/persistence predictions at h=1.
    blocks = [range(n - 24, n - 12), range(n - 12, n)]
    for block in blocks:
        daily = math.fsum(abs(history[t] - history[t - 8]) for t in block)
        persistence = math.fsum(abs(history[t] - history[t - 1]) for t in block)
        assert daily == 0 and persistence > 0
    report = forecast_guarded_direct(history, period=8, horizons=(1,))[1]
    assert report["paired_support"]["daily"] == 24
    assert report["method"] != "persistence"
    assert report["estimate"] == pattern[n % 8]
    assert report["lower"] <= report["estimate"] <= report["upper"]
