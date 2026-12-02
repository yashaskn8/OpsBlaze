import hashlib
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from backend.evaluation.model_manifest import signing_bytes
from backend.evaluation.shadow_ml import WIDTH, digest
from backend.evaluation.shadow_retention import retain


def model_at(number):
    return {'schema': 1, 'dataset_sha256': 'b' * 64, 'sklearn_version': 'test',
            'weights': [0] * WIDTH, 'intercept': number, 'calibration_slope': 1,
            'calibration_intercept': 0, 'threshold': None,
            'baseline': {'target_available': {'1': 1}, 'source_freshness': {'FRESH': 1},
                         'probe_limit': {'2-9': 1}, 'unresolved_effects_on_target': {'0': 1},
                         'disputed_outcomes_on_target': {'0': 1}}}


def bundle(root, generation, model, signer, issued, expires):
    payload = {'schema_version': 1, 'scope': 'READ_ONLY_SHADOW', 'generation': generation,
               'artifact_sha256': digest(model), 'dataset_sha256': model['dataset_sha256'],
               'issued_at': issued, 'expires_at': expires}
    path = root / f'{generation}.model.json'
    manifest = root / f'{generation}.manifest.json'
    path.write_text(json.dumps(model))
    manifest.write_text(json.dumps({'payload': payload, 'signature': signer.sign(signing_bytes(payload)).hex()}))
    return path, manifest


@pytest.fixture
def archive(tmp_path, monkeypatch):
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    key = tmp_path / 'reviewer.raw'
    key.write_bytes(public)
    active, manifest = bundle(tmp_path, 4, model_at(4), signer, 100, 300)
    directory = tmp_path / 'archive'
    directory.mkdir(mode=0o700)
    bundle(directory, 1, model_at(1), signer, 0, 50)
    bundle(directory, 2, model_at(2), signer, 0, 250)
    bundle(directory, 3, model_at(4), signer, 0, 50)
    bundle(directory, 5, model_at(5), signer, 0, 50)
    monkeypatch.setattr('backend.evaluation.model_manifest.time.time', lambda: 200)
    return SimpleNamespace(archive=directory, artifact=active, manifest=manifest, pin=digest(model_at(4)),
                           generation=4, public_key=key, key_pin=hashlib.sha256(public).hexdigest(),
                           grace_days=0, apply=False, signer=signer)


def test_dry_run_and_explicit_retention_preserve_active_digest_and_manifests(archive):
    result = retain(archive, now=200)
    assert [r['state'] for r in result['records']] == ['ELIGIBLE', 'RETAINED', 'PROTECTED', 'PROTECTED']
    assert result['eligible_count'] == 1 and result['removed_count'] == 0
    archive.apply = True
    result = retain(archive, now=200)
    assert result['removed_count'] == 1 and result['promotion_eligible'] is False
    assert not (archive.archive / '1.model.json').exists()
    assert (archive.archive / '1.manifest.json').is_file()
    assert archive.artifact.is_file()
    assert all((archive.archive / f'{g}.model.json').is_file() for g in (2, 3, 5))
    again = retain(archive, now=200)
    assert again['removed_count'] == 0 and again['records'][0]['state'] == 'MANIFEST_ONLY'


def test_grace_period_protects_recent_expiry(archive):
    archive.grace_days = 1
    archive.apply = True
    assert retain(archive, now=200)['removed_count'] == 0


@pytest.mark.parametrize('damage', ['signature', 'model', 'missing_manifest', 'missing_protected',
                                   'unexpected', 'wrong_signer', 'active_conflict', 'future_issue'])
def test_invalid_archive_fails_before_any_deletion(archive, damage):
    path = archive.archive / '5.manifest.json'
    if damage == 'signature':
        envelope = json.loads(path.read_text())
        envelope['signature'] = '0' * 128
        path.write_text(json.dumps(envelope))
    elif damage == 'model':
        (archive.archive / '5.model.json').write_text('{}')
    elif damage == 'missing_manifest':
        path.unlink()
    elif damage == 'missing_protected':
        (archive.archive / '5.model.json').unlink()
    elif damage == 'unexpected':
        (archive.archive / 'unrelated').write_text('untouched')
    elif damage == 'wrong_signer':
        bundle(archive.archive, 5, model_at(5), Ed25519PrivateKey.generate(), 0, 50)
    elif damage == 'active_conflict':
        bundle(archive.archive, 4, model_at(9), archive.signer, 0, 50)
    elif damage == 'future_issue':
        bundle(archive.archive, 5, model_at(5), archive.signer, 201, 300)
    archive.apply = True
    with pytest.raises(ValueError):
        retain(archive, now=200)
    assert (archive.archive / '1.model.json').is_file()


def test_active_approval_expiry_prevents_pruning(archive, monkeypatch):
    archive.apply = True
    monkeypatch.setattr('backend.evaluation.model_manifest.time.time', lambda: 300)
    with pytest.raises(ValueError):
        retain(archive, now=300)
    assert (archive.archive / '1.model.json').is_file()


def test_inventory_bounds(archive, monkeypatch):
    from backend.evaluation import shadow_retention as module

    monkeypatch.setattr(module, 'MAX_ENTRIES', 2)
    with pytest.raises(ValueError, match='excessive'):
        retain(archive, now=200)
    monkeypatch.setattr(module, 'MAX_ENTRIES', 64)
    monkeypatch.setattr(module, 'MAX_ARCHIVE_BYTES', 1)
    with pytest.raises(ValueError, match='byte limit'):
        retain(archive, now=200)


def test_reject_linked_artifact(archive):
    import os

    path = archive.archive / '5.model.json'
    path.unlink()
    os.link(archive.artifact, path)
    with pytest.raises(ValueError, match='single-link'):
        retain(archive, now=200)


def test_cli_dry_run(archive, monkeypatch, capsys):
    import sys

    from backend.evaluation.shadow_retention import main

    monkeypatch.setattr(sys, 'argv', ['retention', '--archive', str(archive.archive),
        '--artifact', str(archive.artifact), '--manifest', str(archive.manifest), '--pin', archive.pin,
        '--public-key', str(archive.public_key), '--key-pin', archive.key_pin, '--generation', '4', '--grace-days', '0'])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)['eligible_count'] == 1
    assert (archive.archive / '1.model.json').is_file()


def test_active_artifact_cannot_be_inside_archive(archive):
    archive.artifact = archive.archive / '3.model.json'
    archive.apply = True
    with pytest.raises(ValueError, match='outside archive'):
        retain(archive, now=200)
    assert (archive.archive / '1.model.json').is_file()


def test_unexpired_active_generation_and_same_digest_remain_protected(archive):
    bundle(archive.archive, 4, model_at(4), archive.signer, 0, 50)
    archive.apply = True
    report = retain(archive, now=200)
    assert report['removed_count'] == 1
    assert (archive.archive / '4.model.json').is_file()
    assert archive.artifact.is_file()
