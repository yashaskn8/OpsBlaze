"""Calibrated offline model artifacts and read-only shadow batch inference."""

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from backend.evaluation.ml_quality import eligible
from backend.evaluation.ml_triage import (
    FEATURES,
    FRESHNESS,
    choose_threshold,
    partition,
)

CATEGORIES = tuple(sorted(FRESHNESS))
WIDTH = 4 + len(CATEGORIES)
MAX_BATCH = 10000
MAX_FILE = 32 * 1024 * 1024
SCHEMA = 1


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def encode(features):
    if not isinstance(features, dict) or set(features) != set(FEATURES):
        raise ValueError('unexpected feature schema')
    if type(features['target_available']) is not bool or features['source_freshness'] not in CATEGORIES:
        raise ValueError('invalid categorical feature')
    values = [features[name] for name in FEATURES[1:4]]
    if any(type(v) is not int or not 0 <= v <= 1000000 for v in values):
        raise ValueError('invalid numeric feature')
    return [int(features['target_available']), *map(math.log1p, values),
            *(int(features['source_freshness'] == category) for category in CATEGORIES)]


def bins(features):
    encode(features)
    return [str(int(features['target_available'])),
            *('0' if features[k] == 0 else '1' if features[k] == 1 else '2-9' if features[k] < 10 else '10+' for k in FEATURES[1:4]),
            features['source_freshness']]


def distribution(rows):
    counts = [Counter() for _ in FEATURES]
    if not rows:
        raise ValueError('empty feature sample')
    for features in rows:
        for count, category in zip(counts, bins(features), strict=True):
            count[category] += 1
    return {name: {k: v / len(rows) for k, v in count.items()} for name, count in zip(FEATURES, counts, strict=True)}


def sigmoid(value):
    if value >= 0:
        return 1 / (1 + math.exp(-value))
    exp = math.exp(value)
    return exp / (1 + exp)


def probability(model, features):
    score = model['intercept'] + sum(w * v for w, v in zip(model['weights'], encode(features), strict=True))
    return sigmoid(model['calibration_slope'] * score + model['calibration_intercept'])


def validate_artifact(model, expected_digest):
    if not isinstance(model, dict) or set(model) != {'schema', 'dataset_sha256', 'sklearn_version', 'weights', 'intercept',
            'calibration_slope', 'calibration_intercept', 'threshold', 'baseline'} or digest(model) != expected_digest:
        raise ValueError('model artifact digest or schema mismatch')
    if type(model['schema']) is not int or model['schema'] != SCHEMA:
        raise ValueError('unsupported model schema')
    def bounded(v):
        return type(v) in (int, float) and -1000000 <= v <= 1000000
    weights = model['weights']
    if (not isinstance(weights, list) or len(weights) != WIDTH or not all(map(bounded, weights))
            or not all(bounded(model[k]) for k in ('intercept', 'calibration_slope', 'calibration_intercept'))
            or (model['threshold'] is not None and (not bounded(model['threshold']) or not 0 <= model['threshold'] <= 1))):
        raise ValueError('invalid model parameters')
    baseline = model['baseline']
    domains = [('0', '1'), *(('0', '1', '2-9', '10+') for _ in FEATURES[1:4]), CATEGORIES]
    if not isinstance(baseline, dict) or set(baseline) != set(FEATURES):
        raise ValueError('invalid baseline')
    for name, domain in zip(FEATURES, domains, strict=True):
        probs = baseline[name]
        if (not isinstance(probs, dict) or not set(probs) <= set(domain) or not probs
                or any(not bounded(v) or not 0 <= v <= 1 for v in probs.values())
                or not math.isclose(sum(probs.values()), 1, abs_tol=1e-9)):
            raise ValueError('invalid baseline distribution')


def fit_artifact(rows):
    """Fit base, sigmoid calibrator, threshold and final evaluation on four disjoint families."""
    import sklearn
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import brier_score_loss, log_loss

    if not isinstance(rows, list) or not 1 <= len(rows) <= 100000:
        raise ValueError('invalid training data size')
    if any(not isinstance(row, dict) or row.get('split') not in ('train', 'calibration', 'validation', 'test') for row in rows):
        raise ValueError('invalid training split')
    regular = partition([row for row in rows if row['split'] != 'calibration'])
    calibration = partition([dict(row, split='validation' if row['split'] == 'calibration' else row['split'])
                             for row in rows if row['split'] != 'validation'])['validation']
    if ({r['family'] for r in calibration} & {r['family'] for r in regular['validation']}
            or {r['case_id'] for r in calibration} & {r['case_id'] for r in regular['validation']}):
        raise ValueError('calibration crosses validation split')
    def xy(records):
        return [encode(r['features']) for r in records], [int(r['expected'] == 'PROPOSE') for r in records]
    x, y = xy(regular['train'])
    base = LogisticRegression(max_iter=1000, random_state=0).fit(x, y)
    cx, cy = xy(calibration)
    calibrator = LogisticRegression(max_iter=1000, random_state=0).fit(base.decision_function(cx).reshape(-1, 1), cy)
    model = {'schema': SCHEMA, 'dataset_sha256': digest(rows), 'sklearn_version': sklearn.__version__,
             'weights': base.coef_[0].tolist(), 'intercept': float(base.intercept_[0]),
             'calibration_slope': float(calibrator.coef_[0][0]), 'calibration_intercept': float(calibrator.intercept_[0]),
             'threshold': None, 'baseline': distribution([r['features'] for r in regular['train']])}
    selected = [(int(r['expected'] == 'PROPOSE'), probability(model, r['features'])) for r in regular['validation'] if eligible(r['features'])]
    model['threshold'] = choose_threshold([y for y, _ in selected], [p for _, p in selected])
    pin = digest(model)
    validate_artifact(model, pin)
    tx, ty = xy(regular['test'])
    raw = base.predict_proba(tx)[:, 1]
    calibrated = [probability(model, r['features']) for r in regular['test']]
    report = {'scope': 'OFFLINE_LABEL_PROBABILITY', 'promotion_eligible': False, 'artifact_sha256': pin,
              'split_counts': {**{k: len(v) for k, v in regular.items()}, 'calibration': len(calibration)},
              'test': {'raw_brier': float(brier_score_loss(ty, raw)), 'calibrated_brier': float(brier_score_loss(ty, calibrated)),
                       'raw_log_loss': float(log_loss(ty, raw, labels=[0, 1])), 'calibrated_log_loss': float(log_loss(ty, calibrated, labels=[0, 1]))}}
    return model, report


def _js_divergence(base, current):
    total = 0.0
    for key in set(base) | set(current):
        p = base.get(key, 0.0)
        q = current.get(key, 0.0)
        m = 0.5 * (p + q)
        if p > 0.0:
            total += 0.5 * p * math.log2(p / m)
        if q > 0.0:
            total += 0.5 * q * math.log2(q / m)
    return min(1.0, max(0.0, total))


def _psi(base, current, eps=1e-6):
    return sum(
        (max(current.get(k, 0.0), eps) - max(base.get(k, 0.0), eps))
        * math.log(max(current.get(k, 0.0), eps) / max(base.get(k, 0.0), eps))
        for k in set(base) | set(current)
    )


def shadow_batch(model, pin, rows, *, drift_threshold=0.2, min_samples=30,
                 psi_threshold=None, jsd_threshold=None):
    validate_artifact(model, pin)
    if (not isinstance(rows, list) or not 1 <= len(rows) <= MAX_BATCH
            or type(min_samples) is not int or not 1 <= min_samples <= MAX_BATCH
            or type(drift_threshold) not in (float, int) or not 0 < drift_threshold <= 1
            or (psi_threshold is not None and (type(psi_threshold) not in (float, int) or psi_threshold <= 0 or not math.isfinite(psi_threshold)))
            or (jsd_threshold is not None and (type(jsd_threshold) not in (float, int) or not 0 < jsd_threshold <= 1))):
        raise ValueError('invalid shadow batch')
    observed = distribution(rows)
    distances, psi_scores, jsd_scores = {}, {}, {}
    for name in FEATURES:
        base, current = model['baseline'][name], observed[name]
        distances[name] = sum(abs(base.get(k, 0) - current.get(k, 0)) for k in set(base) | set(current)) / 2
        psi_scores[name] = _psi(base, current)
        jsd_scores[name] = _js_divergence(base, current)
    max_tv = max(distances.values())
    max_psi = max(psi_scores.values())
    max_jsd = max(jsd_scores.values())
    drifted = (
        max_tv >= drift_threshold
        or (psi_threshold is not None and max_psi >= psi_threshold)
        or (jsd_threshold is not None and max_jsd >= jsd_threshold)
    )
    state = 'INSUFFICIENT_SAMPLE' if len(rows) < min_samples else 'DRIFT' if drifted else 'NO_DRIFT_DETECTED'
    predictions = []
    for row in rows:
        p = probability(model, row)
        propose = state == 'NO_DRIFT_DETECTED' and eligible(row) and model['threshold'] is not None and p >= model['threshold']
        predictions.append({'label_probability': p, 'decision': 'PROPOSE' if propose else 'ABSTAIN'})
    abstentions = sum(1 for item in predictions if item['decision'] == 'ABSTAIN')
    return {'scope': 'OFFLINE_SHADOW_ONLY', 'promotion_eligible': False, 'artifact_sha256': pin,
            'drift_state': state, 'total_variation': distances, 'psi': psi_scores, 'jsd': jsd_scores,
            'max_total_variation': max_tv, 'max_psi': max_psi, 'max_jsd': max_jsd,
            'abstention_rate': abstentions / len(predictions),
            'samples': len(rows), 'predictions': predictions}


def read_json(path):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise ValueError('input too large')
    return json.loads(raw, object_pairs_hook=unique)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('fit', 'shadow'))
    parser.add_argument('--input', required=True)
    parser.add_argument('--artifact', required=True)
    parser.add_argument('--pin')
    args = parser.parse_args()
    if args.mode == 'fit':
        model, report = fit_artifact(read_json(args.input))
        with Path(args.artifact).open('x', encoding='utf-8') as stream:
            json.dump(model, stream, allow_nan=False)
    else:
        if not args.pin:
            parser.error('shadow requires an independently pinned artifact digest')
        report = shadow_batch(read_json(args.artifact), args.pin, read_json(args.input))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
