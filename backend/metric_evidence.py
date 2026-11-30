"""Validate recorded metric and error-budget evidence independently of collection."""

import math
import re

STATES = ("BREACHED", "WITHIN_THRESHOLD", "NO_DATA", "UNAVAILABLE")
BURN_PAIRS = (("5m", "1h", 14.4), ("30m", "6h", 6.0))
BURN_WINDOWS = {window: rate for short, long, rate in BURN_PAIRS for window in (short, long)}
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
METRIC_FIELDS = {"query_sha256", "threshold", "direction", "source", "state", "value"}
SLO_FIELDS = {"source", "budget_period_days", "objective", "state", "breached_pairs", "complete", "windows"}


def finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def digest(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def validate_metric(item, source):
    if (not isinstance(item, dict) or set(item) != METRIC_FIELDS
            or item["source"] != source or not digest(item["query_sha256"])
            or not finite(item["threshold"]) or item["direction"] not in ("above", "below")
            or item["state"] not in STATES):
        raise ValueError("invalid metric evidence")
    value = item["value"]
    if value is None:
        if item["state"] not in ("NO_DATA", "UNAVAILABLE"):
            raise ValueError("missing metric cannot establish threshold state")
        return item["state"]
    if not finite(value):
        raise ValueError("invalid metric value")
    breached = value > item["threshold"] if item["direction"] == "above" else value < item["threshold"]
    expected = "BREACHED" if breached else "WITHIN_THRESHOLD"
    if item["state"] != expected:
        raise ValueError("metric state disagrees with threshold")
    return expected


def validate_slo(item):
    if (not isinstance(item, dict) or set(item) != SLO_FIELDS or item["source"] != "prometheus"
            or type(item["budget_period_days"]) is not int or item["budget_period_days"] != 30
            or not finite(item["objective"]) or not 0 < item["objective"] < 1
            or type(item["complete"]) is not bool):
        raise ValueError("invalid SLO evidence")
    windows = item["windows"]
    if not isinstance(windows, dict) or set(windows) != set(BURN_WINDOWS):
        raise ValueError("invalid SLO windows")
    budget = 1 - item["objective"]
    states = {}
    for name, rate in BURN_WINDOWS.items():
        window = windows[name]
        if (not isinstance(window, dict) or set(window) != METRIC_FIELDS | {"burn_rate", "burn_threshold"}
                or not finite(window["burn_threshold"]) or window["burn_threshold"] != rate
                or not finite(window["threshold"]) or window["threshold"] != budget * rate
                or window["direction"] != "above"):
            raise ValueError("invalid SLO window threshold")
        states[name] = validate_metric({key: window[key] for key in METRIC_FIELDS}, "prometheus")
        value, burn = window["value"], window["burn_rate"]
        if value is None:
            if burn is not None:
                raise ValueError("missing ratio cannot establish burn rate")
        elif not 0 <= value <= 1 or not finite(burn) or burn != value / budget:
            raise ValueError("SLO burn rate disagrees with ratio")
    pairs = [short + "/" + long for short, long, _ in BURN_PAIRS
             if states[short] == states[long] == "BREACHED"]
    complete = all(state not in ("NO_DATA", "UNAVAILABLE") for state in states.values())
    state = "BREACHED" if pairs else "WITHIN_THRESHOLD" if complete else "UNAVAILABLE"
    if item["breached_pairs"] != pairs or item["complete"] != complete or item["state"] != state:
        raise ValueError("SLO summary disagrees with windows")
    return state


def validate_signal(name, item):
    if name == "slo_burn":
        return validate_slo(item)
    if name not in ("latency", "errors", "traffic", "saturation", "loki_errors"):
        raise ValueError("unknown signal")
    return validate_metric(item, "loki" if name == "loki_errors" else "prometheus")
