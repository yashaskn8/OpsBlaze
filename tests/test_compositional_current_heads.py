"""Actual bounded queue observations and captured loaded config revisions."""
from datetime import timedelta
from pathlib import Path

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from tests.test_pinned_typed_local_evidence import NOW, actual_queue


def receipt(kind, payload, *, service='worker', source='instrument', version='v1',
            observed=NOW, ingested=NOW, availability='OBSERVED', eid=None):
    return build_evidence_record(source_kind=kind, target_service=service, source_id=source,
                                 source_version='collector-v1',target_version=version,
                                 payload=payload, observed_at=observed, ingested_at=ingested,
                                 availability=availability, evidence_id=eid)


def findings(rows):
    rec=analyze_operational_evidence(rows,now=NOW,include_compositional_findings=True)
    return rec.evidence_summary['compositional_findings']


@pytest.mark.parametrize('state',['UNAVAILABLE','MISSING','WRONG_REVISION','STALE'])
def test_later_collection_barrier_with_older_sample_clock_cannot_report_old_queue_effect(state,tmp_path):
    # The original bounded Queue.Full is actually reproduced, then the
    # subsequent source collection returns no current sample or another
    # registry version. The old cached sample timestamp is not a new result.
    positive=receipt('resource_queue_metrics',actual_queue(True),observed=NOW-timedelta(seconds=2),
                     ingested=NOW-timedelta(seconds=2),eid='actual-terminal')
    source=tmp_path/'observations.json'
    with pytest.raises(FileNotFoundError):
        source.read_text()
    older=NOW-timedelta(seconds=1000 if state=='STALE' else 3)
    later=receipt('resource_queue_metrics',{} if state in ('MISSING','UNAVAILABLE') else actual_queue(False),
                  version='v2' if state=='WRONG_REVISION' else 'v1', observed=older, ingested=NOW,
                  availability=state if state in ('MISSING','UNAVAILABLE') else 'OBSERVED',eid='later-collection')
    assert findings([positive,later])['supported_local_findings']==[]
    independent=receipt('resource_queue_metrics',actual_queue(True),service='independent',eid='independent-terminal')
    measured=findings([later,independent,positive])['supported_local_findings']
    assert [(x['service'],x['supporting_evidence_ids']) for x in measured]==[('independent',['independent-terminal'])]


def test_coherent_delayed_older_same_revision_sample_does_not_replace_actual_current_head():
    positive=receipt('resource_queue_metrics',actual_queue(True),observed=NOW-timedelta(seconds=2),
                     ingested=NOW-timedelta(seconds=2),eid='actual-terminal')
    delayed=receipt('resource_queue_metrics',actual_queue(False),observed=NOW-timedelta(seconds=3),
                    ingested=NOW,eid='delayed-old')
    measured=findings([delayed,positive])['supported_local_findings']
    assert len(measured)==1 and measured[0]['supporting_evidence_ids']==['actual-terminal']


def loaded_revision(path: Path, expected: str, observed: str, mismatch):
    path.write_text(observed,encoding='utf-8')
    actual=path.read_text(encoding='utf-8')
    return {'config_measurement_available':True,
            'configuration_measurement_scope':'registered_loaded_revision',
            'expected_loaded_revision':expected,'observed_loaded_revision':actual,
            'config_mismatch': mismatch}


@pytest.mark.parametrize('actual,mismatch,positive',[
    ('release-b',True,True),('release-a',False,False),('release-a',True,False),('release-b',False,False),
])
def test_pinned_loaded_revision_observed_mismatch_is_local_only(tmp_path,actual,mismatch,positive):
    row=receipt('deployment_config_change',loaded_revision(tmp_path/'loaded.txt','release-a',actual,mismatch),
                source='ops.config',eid='measured-config')
    f=findings([row]); assert bool(f['local_observations']) is positive
    if positive:
        o=f['local_observations'][0]
        assert o['fault_class']=='configuration_mismatch'
        assert o['observation']=='observed_local_loaded_revision_mismatch'
        assert o['supporting_evidence_ids']==['measured-config']
    assert not f['supported_local_findings'] and f['complete_explanation'] is None
