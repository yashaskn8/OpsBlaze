"""Regression checks for quantized telemetry ranks; no new runtime dependency."""

import numpy as np
import pytest
from backend.investigator.temporal_latent import _spearman_1d, discover_multilag_edges


def _oracle(a, b):
    # Independently compute average tie ranks without any sort or implementation
    # details from the tested module. Each rank is the count strictly less
    # plus half the number equal (an additive constant cancels in correlation).
    def ranks(x):
        return np.sum(x[:, None] > x[None, :], axis=1) + 0.5 * np.sum(
            x[:, None] == x[None, :], axis=1
        )

    ra, rb = ranks(a), ranks(b)
    ra = ra - ra.mean()
    rb = rb - rb.mean()
    return (
        float(ra @ rb / np.sqrt((ra @ ra) * (rb @ rb)))
        if (ra @ ra) * (rb @ rb) > 0
        else 0.0
    )


@pytest.mark.parametrize("seed", range(8))
def test_quantized_average_rank_matches_independent_oracle(seed):
    rng = np.random.default_rng(3191 + seed)
    a = rng.integers(0, 3, 96).astype(float)
    b = rng.integers(0, 7, 96).astype(float)
    expected = _oracle(a, b)
    assert _spearman_1d(a, b) == pytest.approx(expected, abs=1e-12)
    ix = rng.permutation(len(a))
    assert _spearman_1d(a[ix], b[ix]) == pytest.approx(expected, abs=1e-12)


def test_constant_quantized_sensor_has_no_rank_evidence():
    a = np.ones(64)
    b = np.arange(64, dtype=float)
    assert _spearman_1d(a, a) == 0.0
    assert _spearman_1d(a, b) == 0.0
    assert _spearman_1d(b, a) == 0.0


def test_strict_monotone_and_tied_monotone_keep_expected_rank_sign():
    a = np.repeat(np.arange(24, dtype=float), 2)
    assert _spearman_1d(a, a) == pytest.approx(1.0)
    assert _spearman_1d(a, -a) == pytest.approx(-1.0)
    assert _spearman_1d(a, np.square(a)) == pytest.approx(1.0)
    assert _spearman_1d(np.arange(11.0), np.arange(11.0)) == 0.0


def test_independent_binary_sensors_no_chronological_tie_echo():
    # Independent binary streams. Old ordinal tie handling gives rho 0.508506
    # at (1->0, lag 2), crossing the nonlinear gate. True tie-aware rho .271880
    # is below that gate. Preserve the explicit formerly false edge regression.
    x = np.random.default_rng(27).integers(0, 2, size=(90, 2)).astype(float)
    assert _oracle(x[:-2, 1], x[2:, 0]) == pytest.approx(0.2718804383133807, abs=1e-12)
    result = discover_multilag_edges(x, max_lag=2, check_nonlinear=True)
    assert (1, 0) not in result.nonlinear_lagged_edges
    assert 2 not in result.edge_lags.get((1, 0), ())
