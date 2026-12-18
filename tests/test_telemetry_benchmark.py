import pytest

from backend.evaluation.telemetry_benchmark import (
    anomaly_metrics,
    causal_scores,
    quantile_linear,
    rank_metrics,
    rank_services,
    rank_sustained_shift_services,
)


def test_causal_prefix_is_unchanged_by_future():
    prefix = [1., 1., 1., 10., 1.]
    scores = causal_scores(prefix, window=3, floor=1)
    assert scores == [None, None, None, 9., 0.]
    assert causal_scores(prefix + [1e6], window=3, floor=1)[:len(prefix)] == scores


def test_labeled_anomaly_metrics():
    result = anomaly_metrics([1, 1, 1, 10, 1], [False, False, False, True, False], window=3, floor=1)
    assert result['tp'] == result['tn'] == 1
    assert result['fp'] == result['fn'] == 0 and result['f1'] == 1
    assert result['warmup'] == 3


@pytest.mark.parametrize('values', [[1, float('nan')], [True, 1], [1, float('inf')]])
def test_invalid_series(values):
    with pytest.raises(ValueError):
        causal_scores(values)


def test_missing_evaluable_samples_rejected():
    with pytest.raises(ValueError):
        anomaly_metrics([1, 1, 1], [False] * 3, window=3)


def test_service_ranking_excludes_future_and_labels():
    values = {'a': [1, 1, 1, 2, 1, 999], 'b': [1, 1, 1, 10, 1, 1]}
    assert rank_services(values, onset=3, window=3, horizon=2, floor=1) == ['b', 'a']


def test_root_cause_missing_counts_as_miss():
    result = rank_metrics({'1': 'b', '2': 'x', '3': 'b'}, {'1': ['b'], '2': [], '3': ['a', 'b']})
    assert result['top_1'] == pytest.approx(1 / 3)
    assert result['top_3'] == pytest.approx(2 / 3)
    assert result['mrr'] == 0.5 and result['missing_root'] == 1


@pytest.mark.parametrize('predictions', [{}, {'1': ['b', 'b']}, {'1': 'b'}, {'2': ['b']}])
def test_bad_rank_evidence(predictions):
    with pytest.raises(ValueError):
        rank_metrics({'1': 'b'}, predictions)


def test_sustained_shift_suppresses_spike_and_zero_baseline_noise():
    pre = [1.0] * 30
    zero_pre = [0.0, 2.0] * 15
    data = {
        'spike': pre + [1000.0] + [1.0] * 29,
        'zero_center_noise': zero_pre + [0.5] + [0.0, 2.0] * 14 + [0.0],
        'sustained': pre + [3.0] * 30,
    }
    assert rank_sustained_shift_services(data, onset=30, window=30, horizon=30)[0] == 'sustained'
    assert rank_sustained_shift_services({'healthy': [2.0] * 60}, onset=30, window=30, horizon=30) == []


def test_sustained_shift_prefers_earlier_onset_among_equal_shifts():
    data = {
        'late': [1.0] * 40 + [4.0] * 20,
        'early': [1.0] * 30 + [4.0] * 30,
    }
    assert rank_sustained_shift_services(data, onset=30, window=30, horizon=30) == ['early', 'late']


def test_quantile_linear_validates_bounds():
    assert quantile_linear([10.0, 20.0, 30.0, 40.0], 0.25) == pytest.approx(17.5)
    with pytest.raises(ValueError):
        quantile_linear([], 0.5)


def test_sustained_shift_indicator_earliness_and_bounds():
    from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score

    pre = [1.0] * 10
    post_early = [5.0] * 10 + [1.0] * 10
    post_late = [1.0] * 10 + [5.0] * 10
    s_early = sustained_shift_indicator_score(pre, post_early, early_weight=0.45, early_horizon=60)
    s_late = sustained_shift_indicator_score(pre, post_late, early_weight=0.45, early_horizon=60)
    assert s_early > s_late

    with pytest.raises(ValueError):
        sustained_shift_indicator_score([1.0, 1.0], [5.0])
    with pytest.raises(ValueError):
        sustained_shift_indicator_score(pre, post_early, early_horizon=0)


def test_timestamped_sustained_shift_uses_elapsed_time_and_not_sample_index():
    from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score

    options = {"persistence": 3, "early_horizon": 10}
    pre, post = [10.0] * 6, [20.0] * 6
    dense = sustained_shift_indicator_score(pre, post, **options)
    assert sustained_shift_indicator_score(pre, post, post_offsets=list(range(6)), **options) == dense
    late = sustained_shift_indicator_score(pre, post, post_offsets=list(range(9, 15)), **options)
    assert late[1] == 9 and late[0] < dense[0]
    assert sustained_shift_indicator_score(pre, post, post_offsets=[0, 2, 4, 6, 8, 10], **options)[0] == 0
    with pytest.raises(ValueError, match="offset"):
        sustained_shift_indicator_score(pre, post, post_offsets=[0, 1, 1, 3, 4, 5], **options)


def test_directional_shift_can_rank_increase_or_decrease_without_crossing_gaps():
    from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score

    pre = [100.0] * 8
    options = {"persistence": 3, "directional_shift": True}
    ups = sustained_shift_indicator_score(pre, [140.0] * 5, **options)
    downs = sustained_shift_indicator_score(pre, [60.0] * 5, **options)
    assert ups == downs
    assert ups[0] > 0 and ups[1] == 0
    assert sustained_shift_indicator_score(
        pre, [140.0] * 5, post_offsets=[0, 1, 5, 6, 10], **options
    )[0] == 0


def test_directional_shift_does_not_pool_opposing_excursions_into_magnitude():
    from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score

    pre = [100.0] * 8
    options = {"persistence": 3, "directional_shift": True}
    opposite_noise = [10.0, 100.0] * 5
    agreement = [130.0] * 10
    clean = sustained_shift_indicator_score(pre, agreement + [100.0] * 10, **options)
    noisy = sustained_shift_indicator_score(pre, agreement + opposite_noise, **options)
    assert clean == noisy
