import pytest

from backend.evaluation.telemetry_benchmark import MetricScoreOverflow
from backend.monitoring_history import STEP, WINDOW, history_result

END = 7200


def matrix(last="10"):
    values = [[stamp, "1"] for stamp in range(END - WINDOW * STEP, END + STEP, STEP)]
    values[-1][1] = last
    return {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"private": "label"}, "values": values}]}}


def test_latest_point_compared_only_to_earlier_window():
    result = history_result(matrix(), END)
    assert result["state"] == "ANOMALY" and result["samples"] == WINDOW + 1
    assert "private" not in str(result)
    assert history_result(matrix("1"), END)["state"] == "NO_ANOMALY_DETECTED"


@pytest.mark.parametrize("case", ["gap", "extra", "reorder", "nan", "histogram", "warning", "multi", "bad_timestamp", "inf"])
def test_invalid_history_rejected(case):
    payload = matrix()
    series = payload["data"]["result"][0]
    values = series["values"]
    if case == "gap":
        values.pop(3)
    elif case == "extra":
        values.append(values[-1])
    elif case == "reorder":
        values[1], values[2] = values[2], values[1]
    elif case == "nan":
        values[0][1] = "NaN"
    elif case == "inf":
        values[0][1] = "Inf"
    elif case == "histogram":
        series["histograms"] = []
    elif case == "warning":
        payload["warnings"] = ["partial"]
    elif case == "multi":
        payload["data"]["result"].append(series)
    else:
        values[0][0] = True
    with pytest.raises(ValueError):
        history_result(payload, END)


def test_empty_history_is_not_normal():
    payload = matrix()
    payload["data"]["result"] = []
    assert history_result(payload, END) == {"state": "NO_DATA", "samples": 0, "score": None}


@pytest.mark.parametrize("end", [True, 1, END + 1, float(END)])
def test_bad_grid_end(end):
    with pytest.raises(ValueError):
        history_result(matrix(), end)


@pytest.mark.parametrize("baseline,latest", [
    (["-1e308", "1e308"] * (WINDOW // 2), "1e308"),
    (["1e308"] * WINDOW, "1e308"),
    (["-1e308"] * WINDOW, "1e308"),
])
def test_finite_inputs_with_unrepresentable_intermediate_cannot_report_normal(baseline, latest):
    payload = matrix(latest)
    values = payload["data"]["result"][0]["values"]
    for sample, value in zip(values[:-1], baseline, strict=True):
        sample[1] = value
    with pytest.raises(MetricScoreOverflow):
        history_result(payload, END)


def test_duplicate_keeps_count_but_cannot_supply_missing_grid_timestamp():
    payload = matrix()
    values = payload["data"]["result"][0]["values"]
    values[3] = list(values[2])
    with pytest.raises(ValueError, match="misaligned"):
        history_result(payload, END)
