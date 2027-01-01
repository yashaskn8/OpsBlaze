import numpy as np
import pytest

from scripts.genesis18_hidden_guard import twins
from scripts.genesis19_temporal import temporal_hypotheses


def _observations():
    rng = np.random.default_rng(93788)
    x = rng.normal(size=(650, 4))
    x[2:, 1] += 1.1 * x[:-2, 0]
    x[3:, 2] -= 0.8 * x[:-3, 1]
    return x


def test_visible_delay_graph_is_an_observational_hypothesis():
    x = _observations()
    before = x.copy()
    result = temporal_hypotheses(x)
    np.testing.assert_array_equal(before, x)
    assert result.edge_lags == {(0, 1, 2), (1, 2, 3)}
    assert result.status == "observational_hypothesis_only"
    assert result.valid_windows == 642
    assert len(result.candidate_equations) == 4


def test_response_has_no_causal_certification_on_equivalent_worlds():
    left, right, response, no_response = twins(880)
    assert response != no_response
    np.testing.assert_allclose(left, right, atol=1e-12)
    a, b = map(temporal_hypotheses, (left, right))
    assert a.status == b.status == "observational_hypothesis_only"
    assert a.edge_lags == b.edge_lags


def test_time_grid_never_compresses_dropped_ticks_or_interpolates():
    x = _observations()
    dropped = 270
    p = temporal_hypotheses(
        np.delete(x, dropped, axis=0), timestamps=np.delete(np.arange(len(x)), dropped)
    )
    missing = x.copy()
    missing[dropped, 1] = np.nan
    q = temporal_hypotheses(missing)
    assert p.valid_windows == q.valid_windows == 633
    assert p.status == q.status == "observational_hypothesis_only"
    irregular = temporal_hypotheses(x, timestamps=2 * np.arange(len(x)))
    assert irregular.valid_windows == 0
    assert irregular.status == "insufficient_joint_windows"
    assert not irregular.edge_lags


def test_singular_observations_or_constant_channel_dont_supply_evidence():
    x = _observations()
    assert temporal_hypotheses(np.ones((200, 3))).status == "degenerate_observation"
    x[:, 0] = x[:, 1]
    assert temporal_hypotheses(x).status == "rank_deficient"


def test_reversing_the_acquisition_clock_is_rejected():
    x = _observations()
    with pytest.raises(ValueError, match="increase"):
        temporal_hypotheses(x, timestamps=np.arange(len(x))[::-1])
    with pytest.raises(ValueError, match="period"):
        temporal_hypotheses(x, sample_period=0)
    with pytest.raises(ValueError, match="series"):
        temporal_hypotheses(x, order=2.5)


def test_filter_proposal_does_not_escape_into_other_datasets():
    x = _observations()
    context = temporal_hypotheses(x)
    transformed = x.copy()
    for t in range(1, len(x)):
        transformed[t, 1] += 0.62 * transformed[t - 1, 1]
    alt = temporal_hypotheses(transformed)
    assert alt.status == "observational_hypothesis_only"
    assert temporal_hypotheses(x) == context
