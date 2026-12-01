import copy

import pytest

from backend.metric_evidence import BURN_WINDOWS, validate_signal


def metric(value=12, threshold=5, state="BREACHED", source="prometheus", direction="above"):
    return {"value": value, "threshold": threshold, "direction": direction,
            "source": source, "state": state, "query_sha256": "a" * 64}


def slo(values):
    objective = 0.99
    budget = 1 - objective
    windows = {}
    for (name, rate), value in zip(BURN_WINDOWS.items(), values, strict=True):
        threshold = budget * rate
        state = "NO_DATA" if value is None else "BREACHED" if value > threshold else "WITHIN_THRESHOLD"
        windows[name] = {**metric(value, threshold, state), "burn_threshold": rate,
                         "burn_rate": None if value is None else value / budget}
    pairs = [short + "/" + long for short, long in (("5m", "1h"), ("30m", "6h"))
             if windows[short]["state"] == windows[long]["state"] == "BREACHED"]
    complete = None not in values
    return {"source": "prometheus", "budget_period_days": 30, "objective": objective,
            "state": "BREACHED" if pairs else "WITHIN_THRESHOLD" if complete else "UNAVAILABLE",
            "complete": complete, "breached_pairs": pairs, "windows": windows}


@pytest.mark.parametrize("value,threshold,state,direction", [
    (5, 5, "WITHIN_THRESHOLD", "above"), (5, 5, "WITHIN_THRESHOLD", "below"),
    (2, 5, "BREACHED", "below"), (12, 5, "BREACHED", "above"),
    (None, 5, "NO_DATA", "above"), (None, 5, "UNAVAILABLE", "above"),
])
def test_metric_comparison(value, threshold, state, direction):
    assert validate_signal("latency", metric(value, threshold, state, direction=direction)) == state


@pytest.mark.parametrize("change", [
    {"state": "WITHIN_THRESHOLD"}, {"value": None}, {"value": True},
    {"value": float("nan")}, {"value": float("inf")}, {"threshold": True},
    {"threshold": 10 ** 1000}, {"direction": "other"}, {"source": "loki"},
    {"query_sha256": "raw query"}, {"state": "NO_DATA"}, {"extra": "untrusted"},
])
def test_reject_inconsistent_metric(change):
    with pytest.raises(ValueError):
        validate_signal("latency", {**metric(), **change})


def test_loki_source_must_match_signal():
    assert validate_signal("loki_errors", metric(source="loki")) == "BREACHED"
    with pytest.raises(ValueError):
        validate_signal("loki_errors", metric())


@pytest.mark.parametrize("values,expected", [
    ([0.2, 0.2, None, None], "BREACHED"), ([0.2, 0.01, 0.01, 0.01], "WITHIN_THRESHOLD"),
    ([0.01, 0.01, 0.08, 0.08], "BREACHED"), ([0.01, None, 0.01, 0.01], "UNAVAILABLE"),
])
def test_slo_pairs(values, expected):
    assert validate_signal("slo_burn", slo(values)) == expected


@pytest.mark.parametrize("change", [
    {"state": "WITHIN_THRESHOLD"}, {"complete": True}, {"breached_pairs": []},
    {"objective": True}, {"objective": 1}, {"budget_period_days": 7},
    {"windows": {}}, {"source": "loki"},
])
def test_reject_inconsistent_slo_summary(change):
    with pytest.raises(ValueError):
        validate_signal("slo_burn", {**slo([0.2, 0.2, None, None]), **change})


@pytest.mark.parametrize("window,change", [
    ("5m", {"burn_rate": 0}), ("5m", {"burn_threshold": 1}), ("5m", {"threshold": 0}),
    ("5m", {"value": 1.1}), ("5m", {"state": "WITHIN_THRESHOLD"}),
    ("30m", {"burn_rate": 0}), ("30m", {"value": False}),
])
def test_reject_inconsistent_slo_window(window, change):
    evidence = copy.deepcopy(slo([0.2, 0.2, None, None]))
    evidence["windows"][window].update(change)
    with pytest.raises(ValueError):
        validate_signal("slo_burn", evidence)
