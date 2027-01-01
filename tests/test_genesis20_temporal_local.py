import numpy as np
from scripts.genesis20_temporal import _lag_views, matched_hypotheses
from scripts.genesis20_temporal_local import _contest, _dense, arbitrate


def test_contiguous_complete_inputs_dispatch_unchanged():
    rng = np.random.default_rng(9177)
    x = rng.normal(size=(450, 5))
    x[2:, 3] += 0.9 * x[:-2, 0]
    assert arbitrate(x).edge_lags == matched_hypotheses(x).edge_lags
    assert arbitrate(x).evidence == ()


def test_dense_clock_compares_conditional_lags_on_observed_samples():
    rng = np.random.default_rng(51101)
    x = rng.normal(size=(760, 5))
    x[1:, 1] += x[:-1, 0]
    x[3:, 3] += 1.8 * x[:-3, 1]
    x[1::3, 4] = np.nan
    h = _lag_views(x, None, 1.0, 6)
    proposal = _dense(h, 4, 3)
    assert proposal is not None
    edges, channels, n = proposal
    assert edges == {(1, 3, 3)}
    assert 4 not in channels
    assert n > 700
    weak = frozenset({(1, 3, 3), (4, 3, 1), (2, 3, 4)})
    good = frozenset({(1, 3, 3)})
    result = _contest(h, 3, [weak, good], 4)
    assert result is not None and result[0] == good
    assert result[2] < n


def test_declines_when_no_informative_time_pairs():
    x = np.ones((230, 4))
    x[::2] = np.nan
    result = arbitrate(x, timestamps=np.arange(len(x)) * 50.0)
    assert not result.edge_lags
    assert not result.evidence
