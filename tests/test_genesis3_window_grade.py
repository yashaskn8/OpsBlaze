"""Synthetic checks of the bounded external judge, independent of the candidate."""

import numpy as np
import pytest

from scripts import genesis3_window_grade as judge


def test_mismatched_publisher_pin_fails_before_forecasting():
    with pytest.raises(ValueError, match="source mismatch"):
        judge.prepare(judge.PROTOCOL, judge.PROTOCOL, {"clock_sha256": "0" * 64})


def test_all_controls_return_a_complete_ordered_panel():
    for method in judge.METHODS[1:]:
        triples = judge.request(method, [float(i % 24 + 0.5) for i in range(500)], None)
        assert len(triples) == 3
        assert all(0 <= low <= point <= high for point, low, high in triples)


def test_rotating_origins_cover_week_without_target_overlap():
    grid = judge.origins(24 * 168 + 504)
    assert grid.shape == (24, 4) and grid.min() >= 500
    assert set((grid[:7] - 504).ravel() % 168) == set(range(0, 168, 6))
    assert np.all(np.diff(grid.ravel()) >= 6)
    assert np.all((grid + 5) // 168 == grid // 168)
    with pytest.raises(ValueError):
        judge.origins(24 * 168 + 499)


def test_every_request_is_a_fresh_500_slot_prefix(monkeypatch):
    series = list(map(float, range(504 + 24 * 168)))
    seen = {name: [] for name in judge.METHODS}

    def check(name, values, _candidate):
        assert len(values) == 500 and values[0] == values[-1] - 499
        seen[name].append(values[-1] + 1)
        values.clear()
        return [(1.0, 0.0, 2.0)] * 3

    monkeypatch.setattr(judge, "request", check)
    panels, costs = judge.predict(series, None)
    expected = judge.origins(len(series)).ravel().tolist()
    for method in judge.METHODS:
        assert seen[method] == expected
        assert len(panels[method]) == costs[method]["calls"] == len(expected)


def test_runtime_uses_default_selection_and_full_history(monkeypatch):
    def runtime(values, **kwargs):
        assert values == [7.0] * 500
        assert kwargs == {"step_seconds": 3600, "horizons": (1, 3, 6), "lower_bound": 0.0}
        return {"horizons": {f"{3600*h}s": {"estimate": h, "lower_90": 0, "upper_90": h + 1}
                              for h in (1, 3, 6)}}

    monkeypatch.setattr(judge, "forecast_series", runtime)
    assert judge.request("incumbent", [7.0] * 500, None) == [(1, 0, 2), (3, 0, 4), (6, 0, 7)]


def test_naive_indices_and_matured_radii():
    ramp = list(map(float, range(500)))
    for method, lag in (("weekly_naive", 168), ("seasonal_naive", 24), ("persistence", None)):
        rows = judge.request(method, ramp, None)
        for h, (point, lo, hi) in zip(judge.HORIZONS, rows, strict=True):
            assert point == 499 if lag is None else point == 499 + h - lag
            assert hi - point == point - lo == (lag or h)


def test_scores_only_future_hours_and_penalizes_outside_distances():
    series = list(map(float, range(504 + 24 * 168)))
    origins = judge.origins(len(series)).ravel()
    truth = origins[:, None] + np.array([0, 2, 5])
    panel = np.stack([truth + 2, truth + 1, truth + 3], axis=-1)
    panels = dict.fromkeys(judge.METHODS, panel)
    panels["candidate"] = panel - 2
    result = judge.grade(series, panels)
    assert result["joint_superiority"]
    assert not result["calibration_screen"]
    assert result["methods"]["incumbent"]["all"]["winkler90"] == 22
    assert result["methods"]["candidate"]["all"]["mae"] == 0
    assert result["paired_95"]["incumbent"]["mae"] == [-2, -2]
    assert result["paired_95"]["incumbent"]["winkler90"] == [-20, -20]
    for invalid in (panel[:-1], -panel, panel * np.nan, panel[..., ::-1]):
        with pytest.raises(ValueError):
            judge.grade(series, {**panels, "candidate": invalid})
    with pytest.raises(ValueError):
        judge.grade(series, {"candidate": panel})
