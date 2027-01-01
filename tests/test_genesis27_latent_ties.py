"""Quantized telemetry must not manufacture residual latent relationships."""
import numpy as np

from backend.investigator.latent_discovery import _spearman_matrix, discover_latent_pag


def _pair_rank_oracle(data):
    ranks = np.column_stack([
        [sum(other < x for other in col) + (sum(other == x for other in col) - 1) / 2
         for x in col]
        for col in data.T
    ])
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = np.nan_to_num(np.corrcoef(ranks, rowvar=False), nan=0)
    np.fill_diagonal(corr, 1)
    return corr


def test_rank_ties_exact_and_permutation_invariant():
    rng = np.random.default_rng(428)
    data = rng.integers(0, 4, (40, 5)).astype(float)
    data[:, 3] = 0
    expected = _pair_rank_oracle(data)
    np.testing.assert_allclose(_spearman_matrix(data), expected, atol=1e-12)
    np.testing.assert_allclose(_spearman_matrix(data[rng.permutation(len(data))]), expected, atol=1e-12)


def test_independent_sparse_residuals_no_fake_bidirected_edge():
    rng = np.random.default_rng(0)
    data = rng.normal(size=(200, 2))
    residual = (rng.random((200, 2)) < .04).astype(float)
    assert abs(_spearman_matrix(residual)[0, 1]) < .1
    assert discover_latent_pag(data, known_residuals=residual, max_lag=0).bidirected_latent_edges == ()


def test_tied_true_common_cause_preserved():
    rng = np.random.default_rng(190)
    data = rng.normal(size=(200, 3))
    common = (rng.random(200) < .2).astype(float)
    residual = np.column_stack((common, common, rng.normal(size=200)))
    result = discover_latent_pag(data, known_residuals=residual, max_lag=0)
    assert ("v0", "v1") in result.bidirected_latent_edges


def test_unobserved_residual_column_not_ranked_or_used():
    rng = np.random.default_rng(46)
    data = rng.normal(size=(200, 3))
    common = (rng.random(200) < .2).astype(float)
    residual = np.column_stack((common, common, np.full(200, np.nan)))
    result = discover_latent_pag(data, known_residuals=residual, max_lag=0)
    assert ("v0", "v1") in result.bidirected_latent_edges
    assert all("v2" not in edge for edge in result.bidirected_latent_edges)


def test_unique_rank_comparison_unchanged():
    rng = np.random.default_rng(83)
    data = rng.normal(size=(80, 4))
    ranks = np.column_stack([np.argsort(np.argsort(col)).astype(float) for col in data.T])
    np.testing.assert_array_equal(_spearman_matrix(data), np.corrcoef(ranks, rowvar=False))


def test_second_order_separator_when_first_order_has_no_deletions():
    rng = np.random.default_rng(731)
    n = 1024
    z = rng.normal(size=(n, 4))
    z -= z.mean(axis=0)
    q = np.linalg.qr(z)[0] * np.sqrt(n - 1)
    a = q[:, 0]
    b = .4 * q[:, 0] + np.sqrt(.84) * q[:, 1]
    x = 1.1 * a + .9 * b + .3 * q[:, 2]
    y = .8 * a + 1.2 * b + .3 * q[:, 3]
    data = np.column_stack((a, b, x, y))
    first_order = discover_latent_pag(data, variables=['a', 'b', 'x', 'y'], max_cond_size=1)
    second_order = discover_latent_pag(data, variables=['a', 'b', 'x', 'y'], max_cond_size=2)
    assert len(first_order.skeleton_edges) == 6
    assert ("x", "y") not in second_order.skeleton_edges
    assert second_order.separating_sets[("x", "y")] == ("a", "b")
    assert len(second_order.skeleton_edges) == 5


def test_undefined_conditioning_on_duplicate_gauge_cannot_delete_edge():
    rng = np.random.default_rng(24)
    u = rng.normal(size=256)
    v = u + .2 * rng.normal(size=256)
    result = discover_latent_pag(np.column_stack((u, u, v)), max_cond_size=2)
    assert result.skeleton_edges == (("v0", "v1"), ("v0", "v2"), ("v1", "v2"))
    assert result.separating_sets == {}
    assert result.directed_edges == ()
