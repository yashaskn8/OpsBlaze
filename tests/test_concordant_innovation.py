"""Mathematical/causal controls, no synthetic field-accuracy claim."""
import numpy as np
import pytest

from backend.evaluation.concordant_innovation import ConcordantInnovation, _heads


def test_conjunction_respects_channel_alignment():
    level = np.array([[10.,0.],[10.,0.]])
    unrelated = np.array([[0.,10.],[0.,10.]])
    same = np.array([[10.,0.],[10.,0.]])
    l0,j0,c0 = _heads(level,unrelated)
    l1,j1,c1 = _heads(level,same)
    np.testing.assert_array_equal(l0,l1)
    np.testing.assert_array_equal(j0,j1)
    np.testing.assert_array_equal(c0,l0)
    assert c1[0] > c0[0]


def test_persistent_level_not_lost_after_innovation_ends():
    level = np.ones((20,3)) * 10
    innovation = np.zeros_like(level)
    innovation[0] = 15
    l,_,c = _heads(level,innovation)
    assert c[0] >= l[0]
    np.testing.assert_array_equal(c[1:],l[1:])
    assert c[-1] > c[1]


def test_prefix_and_chunk_continuity_and_constants():
    rng = np.random.default_rng(919)
    a = rng.normal(size=(6500,4))
    a[:,1] += a[:,0]
    m = ConcordantInnovation.fit(a[:1500])
    for full, short in zip(m.scores(a[1500:]),m.scores(a[1500:4100]),strict=True):
        np.testing.assert_allclose(full[:len(short)],short,atol=1e-12,rtol=1e-12)
    model = ConcordantInnovation.fit(np.zeros((200,3)))
    for score in model.scores(np.zeros((10,3))):
        np.testing.assert_array_equal(score,np.zeros(10))
    with pytest.raises(ValueError):
        model.scores(np.ones((10,4)))
