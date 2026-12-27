from datetime import datetime, timedelta
import hashlib

import pytest

from scripts.evaluate_ett_forecasts import CHANNELS, SOURCE_SHA256, _load_model, emit


def test_truth_can_be_read_without_importing_a_candidate(tmp_path, monkeypatch):
    # Functional reader fixture, not benchmark data or evidence of accuracy.
    data = tmp_path / "ETTh1.csv"
    first = datetime(2017, 6, 20)
    with data.open("w") as f:
        print("date," + ",".join(CHANNELS), file=f)
        for h in range(24 * 200):
            print((first + timedelta(hours=h)).isoformat() + "," + ",".join([str(h)] * 7), file=f)
    no_candidate = tmp_path / "nonexistent.py"
    with pytest.raises(ValueError, match="source digest"):
        next(emit(no_candidate, data, "dev", False))
    monkeypatch.setitem(SOURCE_SHA256, "dev", hashlib.sha256(data.read_bytes()).hexdigest())
    using_none = list(emit(None, data, "dev", True))
    assert using_none == list(emit(no_candidate, data, "dev", True))
    assert len(using_none) == 1092
    assert all("estimate" not in row for row in using_none)
    with pytest.raises(ValueError, match="model file"):
        next(emit(None, data, "dev", False))


def test_wrong_model_digest_is_rejected_before_python_import(tmp_path):
    model = tmp_path / "model.py"
    model.write_text("raise AssertionError('invalid source was executed')", encoding="utf-8")
    with pytest.raises(ValueError, match="model source digest"):
        _load_model(model, "0" * 64)
