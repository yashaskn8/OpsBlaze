import numpy as np
import pytest

from scripts import genesis3_adaptive_grade as g


def test_scales_preserve_equally_weighted_regions_and_week_blocks():
    values = np.arange(8760)[:8736] * np.arange(1, 6)[:, None]
    targets = np.stack(
        [values[:, 5376::6], values[:, 5378::6], values[:, 5381::6]], axis=-1
    )
    perfect = np.repeat(targets[..., None], 3, axis=-1).astype(float)
    wrong = perfect + np.arange(1, 6)[:, None, None, None]
    forecasts = dict.fromkeys(g.CONTROLS, wrong)
    forecasts["adaptive"] = perfect
    result = g.grade(values, forecasts)
    assert result["joint_superiority"]
    assert result["methods"]["adaptive"]["all"]["n"] == 8400
    assert result["methods"]["direct"]["all"]["mae"] == 3
    assert result["methods"]["direct"]["scaled_winkler90"] == 20
    assert result["paired_95"]["direct"]["delta_mase"] == [-1, -1]
    forecasts["fixed_mean"] = perfect
    assert not g.grade(values, forecasts)["joint_superiority"]
    forecasts["adaptive"] = perfect[:-1]
    with pytest.raises(ValueError):
        g.grade(values, forecasts)
    forecasts["adaptive"] = perfect + [0, 0, -1]
    with pytest.raises(ValueError):
        g.grade(values, forecasts)
    with pytest.raises(ValueError):
        g.grade(values, {})


def test_predict_only_after_consuming_past(monkeypatch):
    class Spy:
        def __init__(self, **kwargs):
            self.count = 0

        def update(self, value):
            assert value == self.count
            self.count += 1
            return {h: {"adaptive": (value, 0, value)} for h in (1, 3, 6)}

    monkeypatch.setattr(g, "Forecaster", Spy)
    panel, costs = g.stream(range(8736))
    assert len(panel) == 560 and costs["calls"] == 8736
    assert panel[0][0][0] == 5375 and panel[-1][-1][0] == 8729


def test_reject_wrong_archive(tmp_path):
    path = tmp_path / "replication.zip"
    path.write_bytes(b"bad")
    with pytest.raises(ValueError, match="archive"):
        g.prepare(path)
