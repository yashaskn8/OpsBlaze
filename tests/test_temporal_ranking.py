"""Label-free temporal ranking regressions; no claim of RCAEval improvement."""

import pytest

from backend.evaluation.benchmark_runner import compare_temporal_rankings, rank_cases
from backend.evaluation.telemetry_benchmark import rank_services, rank_temporal_services

POLICY = {'persistence': 3, 'threshold': 6, 'relative_floor': 0.01}


def test_sustained_change_outranks_single_spike_and_tiny_counter_change():
    data = {
        'spike': [1.] * 60 + [1000.] + [1.] * 29,
        'counter': [10000.] * 60 + [10001.] * 30,
        'persistent': [1.] * 60 + [3.] * 30,
    }
    assert rank_services(data, onset=60)[0] == 'spike'
    assert rank_temporal_services(data, onset=60, **POLICY) == ['persistent']


def test_earlier_equal_sustained_change_ranks_first():
    data = {'late': [1.] * 70 + [4.] * 20, 'early': [1.] * 60 + [4.] * 30}
    assert rank_temporal_services(data, onset=60, **POLICY) == ['early', 'late']


def test_healthy_abstains_and_future_is_not_used():
    data = {'healthy': [1.] * 90, 'another': [4.] * 90}
    assert rank_temporal_services(data, onset=60, **POLICY) == []
    for values in data.values():
        values.extend([100000.] * 3)
    assert rank_temporal_services(data, onset=60, **POLICY) == []


def test_temporal_requires_aligned_sufficient_series():
    with pytest.raises(ValueError, match='equal-length'):
        rank_temporal_services({'a': [1.] * 90, 'b': [1.] * 91}, onset=60, **POLICY)
    with pytest.raises(ValueError, match='invalid temporal ranking policy'):
        rank_temporal_services({'a': [1.] * 62}, onset=60, horizon=2, **POLICY)


def test_blind_runner_preserves_legacy_and_rejects_labels():
    case = {'case_id': 'c', 'onset': 60,
            'series': {'a': [1.] * 60 + [9.] * 30, 'b': [1.] * 90}}
    assert rank_cases([case]) == {'c': ['a', 'b']}
    assert rank_cases([case], temporal_policy=POLICY) == {'c': ['a']}
    with pytest.raises(ValueError):
        rank_cases([{**case, 'root': 'a'}], temporal_policy=POLICY)


def test_paired_temporal_scoring_keeps_abstentions_in_denominator():
    report = {'scope': 'OFFLINE_TEMPORAL_RANKING', 'input_sha256': 'a' * 64,
              'policy': POLICY, 'promotion_eligible': False,
              'baseline': {'a': ['db', 'api'], 'b': ['api', 'db']},
              'temporal': {'a': ['db'], 'b': []}}
    result = compare_temporal_rankings({'a': 'db', 'b': 'api'}, report)
    assert result['temporal']['top_1'] == 0.5
    assert result['baseline']['top_1'] == 1
    assert result['answered_cases'] == result['abstained_cases'] == 1
    assert result['promotion_eligible'] is False
    report['temporal']['b'] = ['unknown']
    with pytest.raises(ValueError, match='unknown candidates'):
        compare_temporal_rankings({'a': 'db', 'b': 'api'}, report)


@pytest.mark.parametrize('policy', [
    {'persistence': 0, 'threshold': 6, 'relative_floor': 0.01},
    {'persistence': 3, 'threshold': float('nan'), 'relative_floor': 0.01},
    {'persistence': 3, 'threshold': 6, 'relative_floor': -1},
])
def test_invalid_temporal_policy_rejected(policy):
    with pytest.raises(ValueError, match='invalid temporal ranking policy'):
        rank_temporal_services({'a': [1.] * 90}, onset=60, **policy)


def test_temporal_cli_publishes_and_scores_paired_report(tmp_path, monkeypatch):
    import hashlib
    import json
    import sys

    from backend.evaluation.benchmark_runner import main

    def pinned(name, value):
        path = tmp_path / name
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        return str(path), hashlib.sha256(raw).hexdigest()

    cases, digest = pinned("cases.json", [
        {"case_id": "case", "onset": 60, "series": {
            "api": [1.] * 60 + [3.] * 30, "db": [1.] * 90}},
    ])
    prediction = tmp_path / "prediction.json"
    monkeypatch.setattr(sys, "argv", ["benchmark", "rank-temporal",
        "--input", cases, "--input-sha256", digest, "--output", str(prediction),
        "--persistence", "3", "--threshold", "6", "--relative-floor", "0.01"])
    main()
    report = json.loads(prediction.read_text())
    assert report["policy"] == POLICY
    assert report["temporal"] == {"case": ["api"]}
    labels, label_digest = pinned("labels.json", {"case": "api"})
    output = tmp_path / "score.json"
    monkeypatch.setattr(sys, "argv", ["benchmark", "compare-temporal",
        "--input", str(prediction), "--input-sha256",
        hashlib.sha256(prediction.read_bytes()).hexdigest(),
        "--labels", labels, "--labels-sha256", label_digest, "--output", str(output)])
    main()
    assert json.loads(output.read_text())["temporal"]["top_1"] == 1
