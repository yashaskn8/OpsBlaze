import hashlib
import json
import sys

import pytest

from backend.evaluation.benchmark_runner import compare_rankings, main, rank_cases
from backend.evaluation.telemetry_benchmark import (
    dependency_sustained_shift_scores,
    rank_dependency_services,
    rank_dependency_sustained_shift_services,
    rank_services,
)


def series():
    return {name: [1] * 60 + [value] * 30 for name, value in
            [('caller', 11), ('db', 10), ('healthy', 1)]}


def test_anomalous_dependency_receives_caller_support():
    result = rank_dependency_services(series(), [['caller', 'db']], onset=60)
    assert result['baseline'] == ['caller', 'db', 'healthy']
    assert result['dependency_aware'] == ['db', 'caller', 'healthy']


def test_healthy_dependency_never_receives_support():
    result = rank_dependency_services(series(), [['caller', 'healthy']], onset=60)
    assert result['dependency_aware'] == result['baseline']


def test_no_graph_matches_existing_baseline():
    assert rank_dependency_services(series(), [], onset=60)['dependency_aware'] == rank_services(series(), onset=60)


def test_cycles_and_edge_order_do_not_amplify_recursively():
    edges = [['caller', 'db'], ['db', 'caller']]
    result = rank_dependency_services(series(), edges, onset=60)
    assert result == rank_dependency_services(series(), edges[::-1], onset=60)
    assert result['dependency_aware'] == ['caller', 'db', 'healthy']


@pytest.mark.parametrize('edges', [None, [['caller', 'caller']], [['caller', 'missing']],
                                   [['caller', 'db'], ['caller', 'db']], [['caller']],
                                   ['caller'], [[{}, 'db']]])
def test_invalid_graph_rejected(edges):
    with pytest.raises(ValueError):
        rank_dependency_services(series(), edges, onset=60)


def test_unaligned_lengths_rejected():
    values = series()
    values['db'].append(9)
    with pytest.raises(ValueError, match='equal-length'):
        rank_dependency_services(values, [], onset=60)


def test_future_samples_do_not_change_ranking():
    values = series()
    edges = [['caller', 'db']]
    original = rank_dependency_services(values, edges, onset=60)
    for data in values.values():
        data.append(1e30)
    assert rank_dependency_services(values, edges, onset=60) == original


def case():
    return {'case_id': 'case-1', 'onset': 60, 'series': series(), 'dependencies': [['caller', 'db']]}


def test_paired_scoring_uses_same_candidates_and_labels():
    predictions = rank_cases([case()], graph=True)
    result = compare_rankings({'case-1': 'db'}, predictions)
    assert result['baseline']['top_1'] == 0
    assert result['dependency_aware']['top_1'] == 1
    assert result['delta']['mrr'] == 0.5
    assert result['promotion_eligible'] is False
    predictions['dependency_aware']['case-1'].pop()
    with pytest.raises(ValueError, match='identical candidate sets'):
        compare_rankings({'case-1': 'db'}, predictions)


def test_rank_rejects_labels_and_missing_graph():
    with pytest.raises(ValueError):
        rank_cases([{**case(), 'root': 'db'}], graph=True)
    value = case()
    del value['dependencies']
    with pytest.raises(ValueError):
        rank_cases([value], graph=True)


def test_cli_pinned_blind_graph_and_compare(tmp_path, monkeypatch):
    def write(name, value):
        path = tmp_path / name
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        return str(path), hashlib.sha256(raw).hexdigest()

    source, pin = write('cases.json', [case()])
    rankings = tmp_path / 'rankings.json'
    monkeypatch.setattr(sys, 'argv', ['runner', 'rank-graph', '--input', source, '--input-sha256', pin,
                                     '--output', str(rankings)])
    main()
    labels, label_pin = write('labels.json', {'case-1': 'db'})
    output = tmp_path / 'result.json'
    monkeypatch.setattr(sys, 'argv', ['runner', 'compare', '--input', str(rankings), '--input-sha256',
                                     hashlib.sha256(rankings.read_bytes()).hexdigest(), '--labels', labels,
                                     '--labels-sha256', label_pin, '--output', str(output)])
    main()
    assert json.loads(output.read_text())['delta']['top_1'] == 1


def test_dependency_sustained_shift_promotes_shared_root_dependency_above_noisy_callers():
    pre = [10.0] * 60
    # Callers amplify dependency error slightly higher/noisier than db, while db starts earlier.
    data = {
        'frontend': pre + [10.0, 10.0, 28.0] + [26.0] * 27,
        'checkout': pre + [10.0, 24.0, 24.0] + [24.0] * 27,
        'db': pre + [19.0] * 30,
        'cache': pre + [10.0] * 30,
    }
    edges = [['frontend', 'checkout'], ['checkout', 'db'], ['frontend', 'db'], ['checkout', 'cache']]
    ranks = rank_dependency_sustained_shift_services(
        data, edges, onset=60, window=60, horizon=30, persistence=5, dep_weight=0.35,
    )
    assert ranks[0] == 'db'
    assert 'cache' not in ranks


def test_dependency_sustained_shift_abstains_on_quiet_or_conflicting_series():
    quiet = {
        'a': [10.0] * 90,
        'b': [10.0] * 90,
    }
    assert rank_dependency_sustained_shift_services(
        quiet, [['a', 'b']], onset=60, window=60, horizon=30, min_score=1.5,
    ) == []
    ambiguous = {
        'a': [10.0] * 60 + [20.0] * 30,
        'b': [10.0] * 60 + [20.0] * 30,
    }
    assert rank_dependency_sustained_shift_services(
        ambiguous, [], onset=60, window=60, horizon=30, min_margin=0.05,
    ) == []
    assert dependency_sustained_shift_scores(ambiguous, [['a', 'b'], ['b', 'a']], onset=60, window=60, horizon=30) != {}
