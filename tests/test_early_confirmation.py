"""Short-evidence recurrence, channel alignment and prefix controls."""
import numpy as np

from backend.evaluation.early_confirmation import EarlyConfirmation, _raw_routes, _two_of_three


def test_repeated_witness_only_same_channel_and_no_future():
    a = np.array([[9.,0.],[0.,9.],[8.,0.],[0.,0.],[0.,0.]])
    expected = np.array([[0.,0.],[0.,0.],[8.,0.],[0.,0.],[0.,0.]])
    np.testing.assert_array_equal(_two_of_three(a),expected)
    np.testing.assert_array_equal(_two_of_three(a[:2]),expected[:2])
    for n in (1,2):
        assert _two_of_three(np.ones((n,2))).shape==(n,2)


def test_strong_concordant_onset_preserved_without_prior_history():
    level=np.array([[9.,0.],[0.,9.]])
    innovation=np.array([[9.,0.],[9.,0.]])
    onset,repeat=_raw_routes(level,innovation)
    assert onset[0]>0 and repeat[0]==0
    assert onset[1]==0
    assert repeat[1]>0


def test_prefix_invariance_across_internal_chunks_and_quiet_constants():
    rng=np.random.default_rng(557)
    a=rng.normal(size=(6000,4))
    a[:,1]+=a[:,0]
    model=EarlyConfirmation.fit(a[:1500])
    for full,prefix in zip(model.scores(a[1500:]),model.scores(a[1500:4000]),strict=True):
        np.testing.assert_allclose(full[:len(prefix)],prefix,atol=1e-12,rtol=1e-12)
    m=EarlyConfirmation.fit(np.zeros((200,3)))
    for score in m.scores(np.zeros((10,3))):
        np.testing.assert_array_equal(score,np.zeros(10))
