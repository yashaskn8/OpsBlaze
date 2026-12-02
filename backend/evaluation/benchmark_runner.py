"""Run bounded, pinned public or private telemetry exports without network access."""

import argparse
import csv
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path

from backend.evaluation.telemetry_benchmark import MAX_SAMPLES, anomaly_metrics, rank_dependency_services, rank_metrics, rank_services, rank_temporal_services

MAX_BYTES = 32 * 1024 * 1024
MAX_CASES = 1000


def read_pinned(path, expected):
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('input size or digest mismatch')
    return raw


def parse_json(raw):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


def nab_point_metrics(csv_bytes, labels, series_id, **detector):
    """NAB native timestamp/value CSV and combined_labels.json, point score only."""
    if not isinstance(labels, dict) or series_id not in labels or not isinstance(labels[series_id], list):
        raise ValueError('missing labels for series')
    reader = csv.DictReader(io.StringIO(csv_bytes.decode('utf-8-sig')))
    if reader.fieldnames != ['timestamp', 'value']:
        raise ValueError('unexpected NAB CSV columns')
    stamps, values = [], []
    for row in reader:
        if len(stamps) >= MAX_SAMPLES or set(row) != {'timestamp', 'value'}:
            raise ValueError('invalid CSV row or series size')
        stamp = datetime.fromisoformat(row['timestamp'])
        if stamp.tzinfo is not None or (stamps and stamp <= stamps[-1]):
            raise ValueError('expected strictly increasing naive NAB timestamps')
        stamps.append(stamp)
        values.append(float(row['value']))
    marked = [datetime.fromisoformat(value) for value in labels[series_id]]
    if len(set(marked)) != len(marked) or not set(marked) <= set(stamps):
        raise ValueError('duplicate or unmatched anomaly labels')
    marked_set = set(marked)
    result = anomaly_metrics(values, [stamp in marked_set for stamp in stamps], **detector)
    return {**result, 'series_id': series_id, 'labeled_points': len(marked),
            'warmup_labeled_points': sum(stamp in marked_set for stamp in stamps[:result['warmup']])}


def rank_cases(cases, *, graph=False, temporal=False):
    """Normalized aligned per-service numeric series; no labels accepted."""
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        raise ValueError('invalid case count')
    if graph and temporal:
        raise ValueError('choose one ranking mode')
    predictions = {}
    required = {'case_id', 'onset', 'series'} | ({'dependencies'} if graph else set())
    for case in cases:
        if not isinstance(case, dict) or set(case) != required:
            raise ValueError('unexpected case fields')
        key = case['case_id']
        if not isinstance(key, str) or not 1 <= len(key) <= 128 or key in predictions:
            raise ValueError('invalid or duplicate case identifier')
        if graph:
            predictions[key] = rank_dependency_services(case['series'], case['dependencies'], onset=case['onset'])
        elif temporal:
            predictions[key] = rank_temporal_services(case['series'], onset=case['onset'])
        else:
            predictions[key] = rank_services(case['series'], onset=case['onset'])
    if graph:
        return {name: {key: ranks[name] for key, ranks in predictions.items()}
                for name in ('baseline', 'dependency_aware')}
    return predictions


def compare_rankings(labels, predictions):
    if not isinstance(predictions, dict) or set(predictions) != {'baseline', 'dependency_aware'}:
        raise ValueError('invalid paired ranking report')
    baseline, candidate = predictions['baseline'], predictions['dependency_aware']
    before, after = rank_metrics(labels, baseline), rank_metrics(labels, candidate)
    if any(set(baseline[key]) != set(candidate[key]) for key in labels):
        raise ValueError('paired rankings require identical candidate sets')
    return {'scope': 'OFFLINE_PAIRED_SERVICE_RANKING', 'promotion_eligible': False,
            'baseline': before, 'dependency_aware': after,
            'delta': {key: after[key] - before[key] for key in ('top_1', 'top_3', 'top_5', 'mrr')}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('nab', 'rank', 'score', 'rank-graph', 'rank-temporal', 'compare'))
    parser.add_argument('--input', required=True)
    parser.add_argument('--input-sha256', required=True)
    parser.add_argument('--labels')
    parser.add_argument('--labels-sha256')
    parser.add_argument('--series-id')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    raw = read_pinned(args.input, args.input_sha256)
    if args.mode in ('rank', 'rank-graph', 'rank-temporal'):
        if args.labels or args.labels_sha256 or args.series_id:
            parser.error('rank must not receive labels')
        report = rank_cases(parse_json(raw), graph=args.mode == 'rank-graph',
                            temporal=args.mode == 'rank-temporal')
    else:
        if not args.labels or not args.labels_sha256:
            parser.error('scoring requires separately pinned labels')
        labels = parse_json(read_pinned(args.labels, args.labels_sha256))
        if args.mode == 'nab':
            if not args.series_id:
                parser.error('NAB requires the series ID from combined_labels.json')
            report = nab_point_metrics(raw, labels, args.series_id)
        elif args.mode == 'compare':
            report = compare_rankings(labels, parse_json(raw))
        else:
            report = rank_metrics(labels, parse_json(raw))
        report.update(input_sha256=args.input_sha256, labels_sha256=args.labels_sha256,
                      promotion_eligible=False)
    with Path(args.output).open('x', encoding='utf-8') as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write('\n')


if __name__ == '__main__':
    main()
