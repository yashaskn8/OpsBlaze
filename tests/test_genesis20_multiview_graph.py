"""Replicated lag measurement controls, not a causal discovery certificate."""

import numpy as np
import pytest

from scripts.genesis18_innovation import innovations
from scripts.genesis20_multiview_graph import _normal, rank


def cancellation():
    rng = np.random.default_rng(7482)
    h, e, f, u, v = rng.normal(size=(5, 3200))
    x = h + e
    y = f.copy()
    y[2:] += h[:-2] - 0.5 * x[:-2]
    a = h + 0.45 * u
    b = h + 0.55 * v
    return np.column_stack([x, y]), a, b


def test_corrected_cross_normal_recovers_known_latent_moment_without_dividing_by_loading():
    rng = np.random.default_rng(6671)
    x = rng.normal(size=(80000, 2))
    a = x + rng.normal(size=x.shape)
    b = x + rng.normal(size=x.shape)
    y = x @ [0.55, -1.2] + rng.normal(size=len(x))
    gram, coef = _normal(a, b, y)
    assert np.all(np.linalg.eigvalsh(gram) > 0)
    np.testing.assert_allclose(coef, [0.55, -1.2], atol=0.025)


def test_true_lag_hypothesis_under_marginal_cancellation():
    x, a, b = cancellation()
    assert (0, 1, 2) not in innovations(x)
    estimate = rank(x, a, b)
    assert estimate.ranked_edges == {(0, 1, 2)}
    assert not estimate.unresolved_targets
    assert estimate.certified is False


def test_sensor_order_scale_offset_invariance_without_modifying_input():
    x, a, b = cancellation()
    data = [z.copy() for z in (x, a, b)]
    direct = rank(x, a, b)
    np.testing.assert_equal(rank(x, b, a), direct)
    perm = np.array([1, 0])
    score = rank(x[:, perm] * [0.8, 4.0] + [2, -1], 3 * a + 4, 3 * b + 4)
    assert {
        (perm[u], perm[v], k) for u, v, k in score.ranked_edges
    } == direct.ranked_edges
    for actual, before in zip((x, a, b), data, strict=True):
        np.testing.assert_array_equal(actual, before)


def test_bad_covariance_missing_short_and_replicate_identity_are_unresolved():
    x, a, b = cancellation()
    missing = a.copy()
    missing[0] = np.nan
    for data, v, w in [
        (x, a, a),
        (x, missing, b),
        (x[:60], a[:60], b[:60]),
        (x, a, -a),
    ]:
        result = rank(data, v, w)
        assert not result.ranked_edges
        assert result.unresolved_targets == (0, 1)
        assert result.certified is False
    with pytest.raises(ValueError):
        rank(x, a[:40], b)


def test_wrapper_checks_declared_replicate_identity_and_timestamps_without_certification():
    from dataclasses import replace

    from scripts.genesis20_multiview_scope import DeclaredReplicateDesign, scoped_rank

    x, a, b = cancellation()
    ts = np.arange(len(x), dtype=np.int64)
    d = DeclaredReplicateDesign(
        "sensor-a", "sensor-b", ("input",), "synthetic fixture", True, True, True, True
    )

    def run(*, design=d, ta=ts, tb=ts, tx=ts, order=6):
        return scoped_rank(
            x,
            a,
            b,
            timestamps=tx,
            view_a_timestamps=ta,
            view_b_timestamps=tb,
            design=design,
            order=order,
        )

    qualified = run()
    assert qualified.hypotheses.ranked_edges == {(0, 1, 2)}
    assert qualified.design_status == "conditional_on_unverified_declaration"
    assert qualified.certified is False
    gap = ts.copy()
    gap[100:] += 1
    for result in (
        run(design=None),
        run(design=replace(d, independent_sensor_errors=False)),
        run(design=replace(d, complete_relevant_shared_inputs=False)),
        run(design=replace(d, view_a_identity=d.view_b_identity)),
        run(design=replace(d, stationary_linear_feed_forward=False)),
        run(ta=ts + 1),
        run(ta=gap, tb=gap, tx=gap),
        run(order=True),
    ):
        assert result.hypotheses.unresolved_targets == (0, 1)
        assert not result.hypotheses.ranked_edges
        assert result.certified is False
        assert result.design_status != "conditional_on_unverified_declaration"
