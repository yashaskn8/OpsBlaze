"""Independent checks of origin indexing, locked roster and paired losses."""

import numpy as np
import pytest

from scripts import genesis3_direct_grade as g


def _perfect():
    values = np.arange(8760)
    truth = np.stack([values[5400::6], values[5402::6], values[5405::6]], axis=1)
    return values, np.repeat(truth[..., None], 3, axis=-1).astype(float)


def test_direct_scoring_counts_last_target_and_retains_full_paired_weeks():
    values, panel = _perfect()
    controls = {name: panel + 1 for name in g.reference.METHODS}
    report = g.grade(values, {**controls, "direct": panel})
    assert report["joint_superiority"]
    assert report["methods"]["direct"]["all"]["n"] == 1680
    for pair in report["paired_95"].values():
        assert pair == {"delta_mae": [-1, -1], "delta_winkler90": [-20, -20]}
    panel[-1, -1] += 560
    report = g.grade(values, {**controls, "direct": panel})
    assert not report["joint_superiority"]
    by_h = report["methods"]["direct"]["by_horizon"]
    assert [by_h[h]["mae"] for h in ("1", "3", "6")] == [0, 0, 1]
    assert by_h["6"]["coverage90"] == pytest.approx(559 / 560)


def test_incomplete_or_invalid_comparisons_cannot_succeed():
    values, panel = _perfect()
    controls = dict.fromkeys(g.reference.METHODS, panel)
    with pytest.raises(ValueError):
        g.grade(values, controls)
    for bad in (panel[:-1], -panel, panel * np.nan, panel + [0, 1, 0]):
        with pytest.raises(ValueError):
            g.grade(values, {**controls, "direct": bad})
    with pytest.raises(ValueError):
        g.grade(values[:-1], {**controls, "direct": panel})
    with pytest.raises(ValueError):
        g.grade(0 * values, {**controls, "direct": panel})


def test_direct_forecast_cutoff(monkeypatch):
    class Spy:
        def __init__(self, **kwargs):
            self.count = 0

        def update(self, value):
            assert value == self.count
            self.count += 1
            return {h: {"direct": (value, 0, value)} for h in (1, 3, 6)}

    monkeypatch.setattr(g, "Forecaster", Spy)
    panels, costs = g.direct(range(8760), 5400)
    assert len(panels) == 560 and costs["calls"] == 8760
    assert panels[0][0][0] == 5399 and panels[-1][2][0] == 8753


def test_protocol_locks_and_source_rejection(tmp_path):
    assert "scripts/genesis3_direct.py" in g.sources()
    path = tmp_path / "bad.zip"
    path.write_bytes(b"bad")
    with pytest.raises(ValueError, match="archive"):
        g.prepare(path)
