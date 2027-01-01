"""Exact rounded-clock horizon invariance for bounded temporal partitions."""

import numpy as np
import pytest
from backend.investigator.temporal_latent import (
    _bin_irregular_series,
    discover_multilag_edges,
)


def _distance_invariant(times, horizon):
    rows = np.arange(len(times), dtype=float)[:, None]
    result = _bin_irregular_series(rows, times, max_lag=horizon)
    assert len(result) > 0
    occupied = np.flatnonzero(np.isfinite(result[:, 0]))
    assert len(occupied) == len(times)
    assert np.array_equal(result[occupied, 0], rows[:, 0])
    original = np.rint((times - times[0]) / np.median(np.diff(times))).astype(np.int64)
    old = np.abs(original[:, None] - original[None, :])
    new = np.abs(occupied[:, None] - occupied[None, :])
    np.testing.assert_array_equal(old <= horizon, new <= horizon)
    np.testing.assert_array_equal(old[old <= horizon], new[old <= horizon])
    assert len(result) <= max(len(times) * 3, 64)


@pytest.mark.parametrize("horizon", [1, 2, 6, 12])
def test_bounded_partition_preserves_every_pair_inside_lag_horizon(horizon):
    times = np.r_[
        np.arange(45),
        100_000 + np.arange(35),
        300_000 + np.arange(25),
        1_000_000 + np.arange(65),
    ].astype(float)
    _distance_invariant(times, horizon)


def test_distinct_late_bins_never_alias_into_final_storage_cell():
    times = np.r_[np.arange(40, dtype=float), 1.0e6, 1.0e6 + 3, 1.0e6 + 7]
    data = np.zeros((len(times), 2))
    data[-3:, 0] = [1.0, 5.0, 11.0]
    result = _bin_irregular_series(data, times, max_lag=6)
    late = np.flatnonzero(np.isfinite(result[:, 0]))[-3:]
    np.testing.assert_array_equal(result[late, 0], [1.0, 5.0, 11.0])
    assert tuple(np.diff(late)) == (3, 4)
    assert len(np.flatnonzero(np.isfinite(result[:, 0]))) == len(times)


def test_unrepresentable_or_over_budget_grid_declines_instead_of_coalescing():
    # Mostly unit spacings preserve median step 1, but 12-tick horizon
    # separators still exceed the bounded grid budget.
    gaps = np.tile([1, 1, 1, 100_000], 36)
    times = np.r_[0, np.cumsum(gaps)].astype(float)
    x = np.random.default_rng(131).normal(size=(len(times), 3))
    assert _bin_irregular_series(x, times, max_lag=12).shape == (0, 3)
    r = discover_multilag_edges(x, timestamps=times, max_lag=12)
    assert not r.lagged_edges and not r.edge_lags
    assert r.selected_lag_order == 0 and r.missing_rows_masked == len(times)
    t = np.r_[np.arange(48, dtype=float), float(2**55)]
    xx = np.zeros((len(t), 2))
    assert _bin_irregular_series(xx, t).shape == (0, 2)


def test_ordinary_in_budget_rounded_grid_is_not_shortened():
    t = np.r_[np.arange(30), np.arange(50, 85)].astype(float)
    x = np.arange(len(t), dtype=float)[:, None]
    result = _bin_irregular_series(x, t, max_lag=4)
    assert len(result) == 85
    np.testing.assert_array_equal(
        np.flatnonzero(np.isfinite(result[:, 0])), t.astype(int)
    )


def test_nonfinite_mismatched_identical_timestamps_decline():
    x = np.random.default_rng(429).normal(size=(120, 3))
    for t in (np.zeros(len(x)), np.arange(119.0), np.r_[np.arange(119.0), np.nan]):
        r = discover_multilag_edges(x, timestamps=t, max_lag=6)
        assert r.selected_lag_order == 0 and not r.edge_lags
        assert r.missing_rows_masked == len(x)


def test_regular_permuted_rows_use_chronological_order():
    rng = np.random.default_rng(991)
    x = rng.normal(size=(330, 4))
    x[3:, 1] += 0.95 * x[:-3, 0]
    t = np.arange(len(x), dtype=float)
    ix = rng.permutation(len(x))
    regular = discover_multilag_edges(x, timestamps=t, max_lag=6)
    permuted = discover_multilag_edges(x[ix], timestamps=t[ix], max_lag=6)
    assert regular.edge_lags == permuted.edge_lags
    assert regular.lagged_edges == permuted.lagged_edges
    assert (0, 1) in permuted.lagged_edges
