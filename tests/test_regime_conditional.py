"""Normal-only regime comparator mathematical and causal invariants."""
import numpy as np
import pytest

from backend.evaluation.regime_conditional import RegimeConditionalInnovation


def training():
    rng = np.random.default_rng(920)
    v = rng.normal(size=(500, 1)).cumsum(axis=0) * .1
    return np.column_stack((v, v + rng.normal(0, .05, (len(v), 1)),
                            rng.normal(0, .2, (len(v), 2))))


def test_scores_are_causal_and_arrays_frozen():
    x = training()
    m = RegimeConditionalInnovation.fit(x[:350])
    a = m.score(x[350:])
    np.testing.assert_allclose(a[:75], m.score(x[350:425]), atol=1e-12, rtol=1e-12)
    for name in m.__slots__:
        assert not getattr(m, name).flags.writeable
    assert np.isfinite(a).all()


def test_cross_channel_relationship_breaks_despite_in_range_values():
    x = training()
    m = RegimeConditionalInnovation.fit(x[:350])
    intact = x[350:425].copy()
    changed = intact.copy()
    # Keep exactly the same per-channel marginal values; break pairing.
    changed[:, 1] = intact[::-1, 1]
    base = m.components(intact)[:, 0]
    challenger = m.components(changed)[:, 0]
    np.testing.assert_array_equal(np.sort(intact, axis=0), np.sort(changed, axis=0))
    assert np.median(challenger) > np.median(base)


def test_constant_ties_merge_and_anomalous_finite_values_stay_bounded():
    m = RegimeConditionalInnovation.fit(np.ones((200, 3)))
    assert len(m.cuts) == 0
    assert np.all(m.score(np.ones((10, 3))) == 0)
    assert np.isfinite(m.score(np.full((10, 3), 1e99))).all()
    with pytest.raises(ValueError):
        m.score(np.full((10, 3), np.inf))
    with pytest.raises(ValueError):
        m.score(np.ones((10, 4)))
