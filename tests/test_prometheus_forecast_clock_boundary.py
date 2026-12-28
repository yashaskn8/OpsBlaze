"""Local diagnostics only. No live service or response activation."""
import httpx
import pytest

from scripts.qualify_live_prometheus import _observed_head_count, _unqualified_forecast_inventory


def _response(value, *, status=200, result_type="vector", multiple=False):
    result = [{"metric": {}, "value": value}]
    if multiple:
        result.append(result[0])
    return httpx.Response(status, json={"status": "success", "data": {"resultType": result_type, "result": result}})


@pytest.mark.parametrize("raw,expected", [("0", 0.0), ("42", 42.0), (0, 0.0), ("NaN", None), ("Inf", None), ("-1", None), (True, None), (None, None)])
def test_measured_count_is_finite_and_preserves_zero(raw, expected):
    assert _observed_head_count(_response([42, raw])) == expected


@pytest.mark.parametrize("response", [
    _response([True, "1"]), _response(["1", "1"]), _response([42]),
    _response([42, "7"], multiple=True), _response([42, "1"], result_type="matrix"),
    _response([42, "1"], status=503), httpx.Response(200, content=b"not json"),
    httpx.Response(200, json={"status": "error", "data": {"result": []}}),
    httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": []}}),
])
def test_ambiguous_missing_or_invalid_diagnostics_are_not_measured(response):
    assert _observed_head_count(response) is None


def test_values_only_history_cannot_create_five_second_forecast():
    # These have no observation clocks; even plentiful finite points and zeros
    # cannot establish equal spacing or a causal availability clock.
    output = _unqualified_forecast_inventory([0.0] * 120, [0.0, 8.0] * 30)
    assert output["prometheus_query_latency_ms"]["diagnostic_samples"] == 120
    assert output["prometheus_tsdb_head_series"]["diagnostic_samples"] == 60
    for value in output.values():
        assert value["status"] == "not_evaluated"
        assert value["step_seconds"] is None
        assert value["forecast"] is None
        assert value["accuracy_metrics"] is None
