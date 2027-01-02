"""Legacy named version points require current source evidence for attribution."""
from datetime import timedelta

import pytest

from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.evidence_admission import classify_evidence_records
from backend.investigator.local_measurements import classify_explicit_legacy_config_point
from backend.investigator.partial_findings import compose_local_findings
from tests.test_pinned_typed_local_evidence import NOW, actual_queue


def row(kind, payload, *, source='collector', service='app', version='rev-a',
        observed=NOW, ingested=NOW, state='OBSERVED', eid=None):
    return build_evidence_record(source_kind=kind,target_service=service,source_id=source,
        source_version='v1',target_version=version,payload=payload,observed_at=observed,
        ingested_at=ingested,availability=state,evidence_id=eid)


def composed(*rows):
    valid=classify_evidence_records(rows,NOW).fresh_records
    return compose_local_findings(valid, rows, now=NOW,hypotheses=(),relations=(),decision='ABSTAIN')


def measured(path, expected, loaded):
    path.write_text(loaded, encoding='utf-8')
    actual=path.read_text(encoding='utf-8')
    return {'expected_version':expected,'observed_version':actual,
            'config_mismatch': expected!=actual,'change_detected':expected!=actual}


@pytest.mark.parametrize('later_state',['UNAVAILABLE','MISSING','WRONG_REVISION','INVALID'])
def test_older_named_config_mismatch_with_newer_failed_collection_not_current(tmp_path,later_state):
    cfg=tmp_path/'loaded.txt'
    first=row('deployment_config_change',measured(cfg,'desired','old'),
              observed=NOW-timedelta(seconds=2),ingested=NOW-timedelta(seconds=2),eid='old-mismatch')
    cfg.unlink()
    with pytest.raises(FileNotFoundError):
        cfg.read_text(encoding='utf-8')
    payload={} if later_state in ('UNAVAILABLE','MISSING') else measured(cfg,'desired','old')
    if later_state=='INVALID':
        payload['config_mismatch']=False
    later=row('deployment_config_change',payload,
              version='new-revision' if later_state=='WRONG_REVISION' else 'rev-a',
              observed=NOW-timedelta(seconds=3),ingested=NOW,
              state=later_state if later_state in ('MISSING','UNAVAILABLE') else 'OBSERVED',eid='late')
    independent=row('resource_queue_metrics',actual_queue(True),service='worker',eid='actual-queue')
    f=composed(first,later,independent)
    assert [o['service'] for o in f['local_observations']]==['worker']
    assert f['supported_local_findings'][0]['supporting_evidence_ids']==['actual-queue']
    assert f['complete_explanation'] is None


def test_legitimate_delayed_same_revision_named_point_preserves_current_mismatch(tmp_path):
    cfg=tmp_path/'loaded.txt'
    current=row('deployment_config_change',measured(cfg,'desired','old'),
        observed=NOW-timedelta(seconds=2),ingested=NOW-timedelta(seconds=2),eid='mismatch')
    delayed=row('deployment_config_change',measured(cfg,'desired','desired'),
        observed=NOW-timedelta(seconds=3),ingested=NOW,eid='delayed')
    assert [o['supporting_evidence_ids'] for o in composed(current,delayed)['local_observations']]==[['mismatch']]


@pytest.mark.parametrize('p,status',[
    ({'expected_version':'v2','observed_version':'v1','config_mismatch':True},'positive'),
    ({'expected_version':'v2','observed_version':'v2','config_mismatch':False,'change_detected':False},'negative'),
    ({'config_mismatch':True},None),
    ({'expected_version':'v2','observed_version':'v2','config_mismatch':True},None),
    ({'expected_version':'v2','observed_version':'v1','config_mismatch':False,'change_detected':False},None),
    ({'expected_version':'v2','observed_version':'bad\nname','config_mismatch':True},None),
    ({'expected_version':'v2','observed_version':'v1','config_mismatch':True,'config_measurement_available':True},None),
])
def test_scope_helper_distinguishes_exact_named_legacy_comparison_from_flags(p,status):
    assert classify_explicit_legacy_config_point(row('deployment_config_change',p))==status
