import pytest

from backend.evaluation.telemetry_benchmark import causal_scores, anomaly_metrics, rank_services, rank_metrics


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
