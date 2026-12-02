import hashlib

import pytest

from backend.evaluation.benchmark_runner import (
    nab_point_metrics,
    parse_json,
    rank_cases,
    read_pinned,
)

CSV = b'timestamp,value\n2020-01-01 00:00:00,1\n2020-01-01 00:00:01,1\n2020-01-01 00:00:02,1\n2020-01-01 00:00:03,10\n'
LABELS = {'series.csv': ['2020-01-01 00:00:03']}


def test_nab_csv_adapter_with_exact_point_labels():
    report = nab_point_metrics(CSV, LABELS, 'series.csv', window=3, floor=1)
    assert report['tp'] == 1 and report['labeled_points'] == 1
    assert report['scope'] == 'POINT_LEVEL_OFFLINE'


def test_unmatched_label_or_reordered_data_rejected():
    with pytest.raises(ValueError):
        nab_point_metrics(CSV, {'series.csv': ['2020-01-01 01:00:00']}, 'series.csv', window=3)
    with pytest.raises(ValueError):
        nab_point_metrics(CSV + b'2020-01-01 00:00:00,1\n', LABELS, 'series.csv', window=3)


def test_pin_and_duplicate_json(tmp_path):
    path = tmp_path / 'data'
    path.write_bytes(CSV)
    assert read_pinned(path, hashlib.sha256(CSV).hexdigest()) == CSV
    with pytest.raises(ValueError):
        read_pinned(path, '0' * 64)
    with pytest.raises(ValueError):
        parse_json(b'{"case":1,"case":2}')


def test_rank_blind_input_and_reject_oracle_fields():
    case = {'case_id': 'opaque-1', 'onset': 60, 'series': {'a': [1] * 90, 'b': [1] * 60 + [2] * 30}}
    assert rank_cases([case]) == {'opaque-1': ['b', 'a']}
    with pytest.raises(ValueError):
        rank_cases([{**case, 'root': 'b'}])
    with pytest.raises(ValueError):
        rank_cases([case, case])
