"""Synthetic controls for the independent forecast comparison. No held data."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from scripts import genesis3_independent as audit


def test_source_pins_canonical_lf_and_changed_file_refused(tmp_path, monkeypatch):
    expected = audit.sources()
    for name in expected:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(
            Path(name).read_text(encoding="utf-8").replace("\n", "\r\n").encode()
        )
    monkeypatch.chdir(tmp_path)
    assert audit.sources() == expected
    audit.PROTOCOL.write_bytes(b"{}")
    with pytest.raises(ValueError, match="frozen source"):
        audit.sources()


def _rows():
    start = datetime(2017, 1, 1)
    for i in range(12):
        stamp = start + timedelta(minutes=10 * i)
        yield f"{stamp:%m/%d/%Y %H:%M},a,b,c,d,e,{i},{2 * i},{3 * i}"


def test_project_only_closed_complete_hours_and_no_weather():
    rows = list(_rows())
    assert audit.project(rows, 2) == [[2.5, 8.5], [5, 17], [7.5, 25.5]]
    for bad in (rows[1:], rows[:-1], rows + rows[:1], [rows[1], *rows[1:]]):
        with pytest.raises(ValueError):
            audit.project(bad, 2)
    for value in ("nan", "inf", "-1", "", "1,2"):
        with pytest.raises(ValueError):
            audit.project([*rows[:-1], rows[-1].rsplit(",", 1)[0] + "," + value], 2)


def test_reject_changed_input_before_decompression(tmp_path):
    path = tmp_path / "source.zip"
    path.write_bytes(b"not archived")
    with pytest.raises(ValueError, match="pin"):
        audit.prepare(path)


def test_consumed_replay_cannot_overwrite_predictions_or_score_an_unpinned_file(
    tmp_path, monkeypatch
):
    prior = tmp_path / "prior.json"
    prior.write_bytes(b"existing predictions")
    monkeypatch.setattr(audit, "PRIVATE", prior)
    monkeypatch.setattr(audit, "prepare", lambda path: [])
    monkeypatch.setattr(sys, "argv", ["independent", "predict"])
    with pytest.raises(FileExistsError):
        audit.main()
    assert prior.read_bytes() == b"existing predictions"
    monkeypatch.setattr(sys, "argv", ["independent", "score", "0" * 64])
    with pytest.raises(ValueError, match="prediction pin"):
        audit.main()


@pytest.mark.parametrize(
    "name,point",
    [
        ("weekly_naive", 5),
        ("seasonal_median_7", 77),
        ("persistence", 167),
        ("rolling_mean_24", 155.5),
    ],
)
def test_target_aligned_lags_and_maturity(name, point):
    model = audit.Baseline(name)
    for i in range(168):
        forecasts = model.update(float(i))
        assert (forecasts[6][name][1] is not None) == (i >= 29)
    assert forecasts[6][name][0] == point


def test_future_mutation_cannot_change_issued_forecasts():
    values = [float(x % 24) for x in range(366)]
    for name in audit.METHODS:
        before, costs = audit.replay(name, values, 360)
        after, _ = audit.replay(name, values[:360] + [1e5] * 6, 360)
        assert before == after
        assert np.array(before).shape == (1, 3, 3)
        assert costs["calls"] == (1 if name.startswith("opsblaze") else 366)


def _fixture():
    values = np.tile(np.arange(336.0), (3, 1))
    truth = values[:, np.arange(168, 336, 6)[:, None] + np.array([0, 2, 5])]
    forecasts = {
        name: np.stack([truth, truth - 1, truth + 1], -1) for name in audit.METHODS
    }
    forecasts["analogue"] += 3
    return values, forecasts


def test_paired_site_week_scoring_one_block_not_three_sites():
    values, forecasts = _fixture()
    result = audit.grade(values, forecasts, dev=144, start=168)
    assert result["target_week_blocks"] == 1
    assert result["methods"]["analogue"]["all"] == {
        "n": 252,
        "mae": 3,
        "mase": 3,
        "rmse": 3,
        "coverage90": 0,
        "mean_width": 2,
        "winkler90": 42,
    }
    assert result["methods"]["persistence"]["by_horizon"]["6"]["n"] == 84
    assert result["paired_95"]["persistence"] == {
        "delta_mae": [3, 3],
        "delta_winkler90": [40, 40],
    }
    assert not result["joint_superiority"]


def test_unmatched_roster_nonfinite_or_inverted_interval_is_not_silently_excluded():
    values, forecasts = _fixture()
    bad = forecasts.copy()
    del bad["online_raw"]
    for replacement in (None, [1, 2, 3], [float("inf"), 1, 2]):
        panel = forecasts["analogue"].copy()
        panel[0, 0, 0] = replacement
        with pytest.raises(ValueError):
            audit.grade(values, {**forecasts, "analogue": panel}, dev=144, start=168)
    for invalid in (
        bad,
        {**forecasts, "analogue": panel[:, 1:]},
        {**forecasts, "extra": panel},
    ):
        with pytest.raises(ValueError):
            audit.grade(values, invalid, dev=144, start=168)
