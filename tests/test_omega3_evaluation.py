"""Small reference cases for the research-only graders and estimators."""

from collections import Counter

import numpy as np
import pyarrow as pa

from scripts.omega3_forecast import _features, _labels, _select
from scripts.omega3_nezha import _origin


def test_censoring_horizon_and_reappearing_devices():
    def day(stamp, devices, failures):
        return stamp, pa.array(devices), None, np.isin(devices, failures)

    days = [
        day(0, [10, 11, 12, 13], []),
        day(1, [10, 12, 13], [13]),
        day(2, [10, 11], []),
        day(3, [10, 11, 12], [12]),
    ]
    lead, known = _labels(days)
    assert lead.tolist() == [0, 0, 3, 1]
    assert known.tolist() == [True, False, True, True]


def test_warning_budget_excludes_cooldown_and_preserves_integer_change():
    ids = np.array([8, 9, 1, 3])
    selected = _select(ids, np.array([1.0, 0.9, 0.9, 0.2]), np.array([8]), 2)
    assert ids[selected].tolist() == [1, 9]
    before = np.zeros((2, 9), dtype=np.int64)
    before[:, 4] = 2**54
    after = before.copy()
    after[:, 4] += 1
    features = _features(after, before, np.array([True, False]))
    assert features[0, 23] == 1
    assert features[1, 23] == 0


def test_request_conditioning_rejects_load_and_remote_only_errors():
    baseline = Counter(
        {
            ("api", "line", ""): 100,
            ("api", "error", ""): 5,
            ("store", "calls", "get"): 80,
            ("store", "continued", "get"): 75,
            ("store", "duration", "get"): 800,
        }
    )
    peak = Counter({k: v * 10 for k, v in baseline.items()})
    peak["client", "remote", ""] = 5000
    assert _origin(baseline, peak) == []
    peak["store", "continued", "get"] = 100
    peak["store", "duration", "get"] = 800
    assert _origin(baseline, peak)[0][0] == "store"
