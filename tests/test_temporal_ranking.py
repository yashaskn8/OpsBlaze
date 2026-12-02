"""Label-free temporal ranking regressions; no claim of RCAEval improvement."""

import pytest

from backend.evaluation.benchmark_runner import rank_cases
from backend.evaluation.telemetry_benchmark import rank_services, rank_temporal_services


def test_sustained_change_outranks_single_spike_and_tiny_counter_change():
    data = {
        'spike': [1.] * 60 + [1000.] + [1.] * 29,
        'counter': [10000.] * 60 + [10001.] * 30,
        'persistent': [1.] * 60 + [3.] * 30,
    }
    assert rank_services(data, onset=60)[0] == 'spike'
    assert rank_temporal_services(data, onset=60) == ['persistent']


def test_earlier_equal_sustained_change_ranks_first():
    data = {'late': [1.] * 70 + [4.] * 20, 'early': [1.] * 60 + [4.] * 30}
    assert rank_temporal_services(data, onset=60) == ['early', 'late']


def test_healthy_abstains_and_future_is_not_used():
    data = {'healthy': [1.] * 90, 'another': [4.] * 90}
    assert rank_temporal_services(data, onset=60) == []
    for values in data.values():
        values.extend([100000.] * 3)
    assert rank_temporal_services(data, onset=60) == []


def test_temporal_requires_aligned_sufficient_series():
    with pytest.raises(ValueError, match='equal-length'):
        rank_temporal_services({'a': [1.] * 90, 'b': [1.] * 91}, onset=60)
    with pytest.raises(ValueError, match='at least three'):
        rank_temporal_services({'a': [1.] * 62}, onset=60, horizon=2)


def test_blind_runner_preserves_legacy_and_rejects_labels():
    case = {'case_id': 'c', 'onset': 60,
            'series': {'a': [1.] * 60 + [9.] * 30, 'b': [1.] * 90}}
    assert rank_cases([case]) == {'c': ['a', 'b']}
    assert rank_cases([case], temporal=True) == {'c': ['a']}
    with pytest.raises(ValueError):
        rank_cases([{**case, 'root': 'a'}], temporal=True)
