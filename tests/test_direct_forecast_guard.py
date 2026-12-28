import math

import numpy as np
import pytest

from backend.evaluation.direct_forecast_guard import (
    _DIM,
    _feature,
    _Horizon,
    _Issued,
    forecast_guarded_direct,
)


def test_matured_feedback_and_missing_target_never_train_early():
    state = _Horizon()
    issued = _Issued(2, 0.0, {"daily": 1.0}, 0.0, (-1.0, 1.0))
    state.pending.append(issued)
    state.mature(2, [0.0, 0.0])
    assert len(state.trained) == len(state.residuals) == 0
    state.mature(3, [0.0, 0.0, None])
    assert len(state.trained) == len(state.residuals) == 0
    state.pending.append(
        _Issued(3, 0.0, {"daily": 2.0}, 0.0, (-1.0, 1.0))
    )
    state.mature(4, [0.0, 0.0, None, 3.0])
    assert len(state.trained) == 1 and list(state.residuals) == [3.0]
    assert state.alpha < 0.10


def test_only_past_exact_lag_indices_exist_and_no_missing_imputation():
    # Values after origin should never leak, even though available to the replay harness.
    a = [float(i) for i in range(20)]
    b = a[:8] + [9000.0] * 12
    row1, d1, w1 = _feature(a, 8, 6, 4, 7.0, 1.0, 0)
    row2, d2, w2 = _feature(b, 8, 6, 4, 7.0, 1.0, 0)
    np.testing.assert_array_equal(row1, row2)
    assert d1 is d2 is w1 is w2 is None


def test_guard_needs_two_actual_paired_improving_blocks_and_recent_support():
    state = _Horizon()
    for target in range(24):
        state.comparisons["ridge"].append((target, 0.1 if target < 12 else 2.0, 1.0))
    assert state.choose({"ridge": 2.0}, 1.0, 24, 1) == ("persistence", 1.0)
    state.comparisons["ridge"].clear()
    for target in range(24):
        state.comparisons["ridge"].append((target, 0.5, 1.0))
    assert state.choose({"ridge": 2.0}, 1.0, 24, 1) == ("ridge", 2.0)
    assert state.choose({"ridge": 2.0}, 1.0, 40, 1) == ("persistence", 1.0)


def test_cold_start_retains_naive_and_explicitly_abstains_without_band_support():
    x = [float(i * i % 7) for i in range(18)]
    for row in forecast_guarded_direct(x).values():
        assert row["estimate"] == x[-1] and row["method"] == "persistence"
        if row["lower"] is not None:
            assert row["lower"] <= row["estimate"] <= row["upper"]
    assert forecast_guarded_direct([None] * 20)[1]["estimate"] is None
    assert forecast_guarded_direct(x + [None] * 7)[1]["estimate"] is None


def test_daily_compensation_can_earn_gate_on_real_chronological_periodic_control():
    pattern = [0.0, 1.0, 8.0, 5.0, 3.0, 1.0, 0.0, 4.0]
    values = pattern * 45
    out = forecast_guarded_direct(values, period=8)
    for h, row in out.items():
        assert row["method"] in {"daily", "weekly", "ridge"}
        assert abs(row["estimate"] - pattern[(h - 1) % 8]) < 0.01
        assert row["lower"] <= row["estimate"] <= row["upper"]


@pytest.mark.parametrize(
    "bad", [[True], [float("nan")], [float("inf")], [10**401], [1.0] * 4097]
)
def test_invalid_series_contract(bad):
    with pytest.raises(ValueError):
        forecast_guarded_direct(bad)


def test_bounded_finite_scale_and_deterministic_unchanged_behavior():
    x = [0.0] * 80 + [1e98 if i % 4 else 0.0 for i in range(280)]
    first = forecast_guarded_direct(x, lower=0.0, upper=1e100)
    assert first == forecast_guarded_direct(x, lower=0.0, upper=1e100)
    for row in first.values():
        assert all(math.isfinite(row[k]) for k in ("estimate", "lower", "upper"))
        assert 0 <= row["lower"] <= row["estimate"] <= row["upper"] <= 1e100
        assert row["mature_training_rows"] <= 144


def test_preregistered_dual_archive_rosters_and_truth_rejection(tmp_path):
    import hashlib
    import json

    from scripts.qualify_omega_xv_dual_forecast_guard import _inputs, identities

    assert len(identities("dev")) == 162
    assert len(identities("held")) == 145
    dataset, origin, channel = min(identities("dev"))
    raw = json.dumps(
        {
            "dataset": dataset,
            "origin": origin,
            "channel": channel,
            "history": [1.0] * 360,
            "actual": 2.0,
        }
    ).encode()
    p = tmp_path / "untrusted.jsonl"
    p.write_bytes(raw)
    with pytest.raises(ValueError, match="history-only"):
        _inputs(p, hashlib.sha256(raw).hexdigest(), "dev")


def test_ridge_batch_uses_only_observed_matured_targets_and_evicts_in_order():
    from backend.evaluation.direct_forecast_guard import _ridge_path

    rng = np.random.default_rng(516)
    x = rng.normal(size=(220, _DIM))
    origins = np.arange(220) + 1
    y = rng.normal(size=220)
    y[::7] = np.nan
    y[-6:] = np.nan
    result = _ridge_path(x, origins, 6, y)
    for i, actual in enumerate(result):
        rows = np.flatnonzero((origins + 6 <= origins[i]) & np.isfinite(y))[-144:]
        if len(rows) < 20:
            assert actual is None
        else:
            z = x[rows]
            expected = x[i] @ np.linalg.solve(z.T @ z + 2 * np.eye(_DIM), z.T @ y[rows])
            assert actual == pytest.approx(float(np.clip(expected, -6, 6)), abs=1e-12)
    changed = y.copy()
    changed[150:] = 100
    assert _ridge_path(x, origins, 6, changed)[:156] == result[:156]


def test_frozen_gap_series_retains_guarded_direct_output():
    values = [None if i % 13 == 5 else float(i*i % 51 + (i % 8)*10) for i in range(362)]
    rows = forecast_guarded_direct(values)
    assert [rows[i]["method"] for i in (1, 3, 6)] == ["daily", "daily", "ridge"]
    assert rows[6]["estimate"] == pytest.approx(50.048300598809206)
    assert rows[6]["lower"] == pytest.approx(19.8272143362012)
    assert rows[6]["upper"] == pytest.approx(71.65934849544456)
