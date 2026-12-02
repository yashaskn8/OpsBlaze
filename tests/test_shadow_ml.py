import copy

import pytest

from backend.evaluation.shadow_ml import (
    digest,
    fit_artifact,
    shadow_batch,
    validate_artifact,
)


def rows():
    return [{'case_id': f'{split}-{i}', 'family': f'{split}-{i // 10}', 'split': split,
             'features': {'target_available': True, 'unresolved_effects_on_target': i % 2,
                          'disputed_outcomes_on_target': 0, 'probe_limit': 2,
                          'source_freshness': 'FRESH' if i % 2 == 0 else 'EXPIRED'},
             'expected': 'PROPOSE' if i % 2 == 0 else 'ABSTAIN'}
            for split in ('train', 'calibration', 'validation', 'test') for i in range(40)]


@pytest.fixture(scope='module')
def trained():
    return fit_artifact(rows())


def test_actual_calibration_and_artifact(trained):
    model, report = trained
    assert report['split_counts'] == dict.fromkeys(('train', 'calibration', 'validation', 'test'), 40)
    assert report['artifact_sha256'] == digest(model)
    assert report['test']['calibrated_brier'] >= 0
    assert report['promotion_eligible'] is False
    validate_artifact(model, digest(model))


def test_test_labels_cannot_change_model_parameters(trained):
    data = rows()
    for row in data:
        if row['split'] == 'test':
            row['expected'] = 'ABSTAIN' if row['expected'] == 'PROPOSE' else 'PROPOSE'
    changed, _ = fit_artifact(data)
    original = trained[0]
    assert {k: v for k, v in changed.items() if k != 'dataset_sha256'} == {k: v for k, v in original.items() if k != 'dataset_sha256'}


@pytest.mark.parametrize('field', ['family', 'case_id'])
def test_calibration_overlap_rejected(field):
    data = rows()
    target = next(r for r in data if r['split'] == 'calibration')
    target[field] = next(r[field] for r in data if r['split'] == 'validation')
    with pytest.raises(ValueError, match='calibration crosses'):
        fit_artifact(data)


def test_shadow_is_non_authorizing_and_guards_ineligible(trained):
    model, _ = trained
    batch = [r['features'] for r in rows() if r['split'] == 'test']
    result = shadow_batch(model, digest(model), batch)
    assert result['drift_state'] == 'NO_DRIFT_DETECTED'
    assert result['promotion_eligible'] is False
    assert all(p['decision'] == 'ABSTAIN' for p, f in zip(result['predictions'], batch) if f['unresolved_effects_on_target'])
    assert result['predictions'][0]['decision'] == 'PROPOSE'


def test_drift_or_small_sample_abstains(trained):
    model, _ = trained
    f = rows()[0]['features']
    for batch, expected in [([f], 'INSUFFICIENT_SAMPLE'), ([dict(f, target_available=False)] * 40, 'DRIFT')]:
        result = shadow_batch(model, digest(model), batch)
        assert result['drift_state'] == expected
        assert all(p['decision'] == 'ABSTAIN' for p in result['predictions'])


def test_tampered_artifact_rejected_even_with_recomputed_pin_if_malformed(trained):
    original = trained[0]
    changed = copy.deepcopy(original)
    changed['weights'][0] = 1000001
    for pin in (digest(original), digest(changed)):
        with pytest.raises(ValueError):
            validate_artifact(changed, pin)
