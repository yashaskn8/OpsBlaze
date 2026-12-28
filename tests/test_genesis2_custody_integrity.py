"""Pure custody controls; no claim of field intelligence from synthetic checks."""

import pytest

from scripts.score_genesis2_collective import calibrate
from scripts.score_genesis2_wikimedia import support_grade
from scripts.score_genesis_collective import grade


def test_duplicate_truth_window_must_fail_closed():
    truth = [
        {
            "window_id": "n",
            "case_id": "c",
            "group": "g",
            "split": "held",
            "incident": False,
        },
        {
            "window_id": "i",
            "case_id": "c",
            "group": "g",
            "split": "held",
            "incident": True,
        },
    ]
    pred = {
        "predictions": [
            {"window_id": "n", "split": "held", "scores": {"card:mean": 0.0}},
            {"window_id": "i", "split": "held", "scores": {"card:mean": 1.0}},
        ]
    }
    assert (
        grade(truth, [pred], {"card:mean": 0.5}, expected_cases=1)["methods"][
            "card:mean"
        ]["all"]["f1"]
        == 1
    )
    with pytest.raises(ValueError, match="duplicate"):
        grade(truth + [truth[0]], [pred], {"card:mean": 0.5}, expected_cases=1)


def test_calibration_tie_choose_no_referral_not_held_tuning():
    truth = [
        {"window_id": "n", "incident": False},
        {"window_id": "i", "incident": True},
    ]
    sub = {
        "predictions": [
            {
                "window_id": i,
                "split": "cal",
                "scores": {"card:mean": 0.3, "native:x": 0.6},
            }
            for i in ("i", "n")
        ]
    }
    result = calibrate(truth, sub)
    assert result["thresholds"] == {"card:mean": None, "native:x": 0.5}
    assert result["calibration_metrics"]["card:mean"]["tp"] == 0
    assert result["calibration_metrics"]["native:x"]["fp"] == 1


def test_forecast_interval_without_point_rejected_not_silently_removed():
    with pytest.raises(ValueError, match="interval without point"):
        support_grade(
            [0.0] * 12,
            [
                {
                    "method": "online_raw",
                    "origin": 6,
                    "horizon": 1,
                    "estimate": None,
                    "lower": 0.0,
                    "upper": 1.0,
                }
            ],
            6,
            12,
        )
