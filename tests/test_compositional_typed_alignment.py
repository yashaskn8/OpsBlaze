"""Disclosed controls for shared typed measurement interpretation.

Terminal failure is measured separately from generic saturation, recovered waits,
and shared cluster pressure. These are regression controls, not unseen accuracy.
"""
from dataclasses import replace
from datetime import timedelta

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from tests.test_pinned_typed_local_evidence import (
    NOW, actual_queue, compact_pg, full_pg, q_payload, receipt,
)


def findings(rows):
    result = analyze_operational_evidence(rows, now=NOW, include_compositional_findings=True)
    return result.evidence_summary['compositional_findings']


@pytest.mark.parametrize('row', [
    compact_pg(),
    full_pg(),
    full_pg(lock_waiting_queries=4, connection_utilization=.8),
    compact_pg(lock_waiting_queries=1, max_lock_wait_seconds=-1),
    q_payload(queue_depth=3, cpu_utilization=.9),
    q_payload(failed_enqueue_count=0, cpu_utilization=.9),
    q_payload(failed_enqueue_count=3, cpu_utilization=.9),
    q_payload(queue_wait_ms=0, cpu_utilization=.9),
])
def test_scoped_unlocalized_or_inconsistent_counters_do_not_become_local_faults(row):
    f = findings([row])
    assert f['supported_local_findings'] == []
    assert f['local_observations'] == []


@pytest.mark.parametrize('row', [
    compact_pg(lock_waiting_queries=1),
    full_pg(ungranted_locks=2),
    q_payload(),
    receipt('resource_queue_metrics', actual_queue(True)),
])
def test_precise_terminal_or_lock_observation_has_local_effect_without_incident_closure(row):
    f = findings([row])
    assert len(f['supported_local_findings']) == 1
    assert f['supported_local_findings'][0]['supporting_evidence_ids'] == [row.evidence_id]
    assert f['complete_explanation'] is None


def test_real_recovered_or_clean_enqueue_has_no_terminal_effect():
    row = receipt('resource_queue_metrics', actual_queue(False))
    assert not findings([row])['supported_local_findings']


def test_invalid_new_head_blocks_valid_typed_old_head():
    valid = q_payload(cpu_utilization=.9)
    old_time = NOW-timedelta(seconds=1)
    old = replace(valid, observed_at=old_time, ingested_at=old_time)
    invalid = q_payload(failed_enqueue_count=3, cpu_utilization=.9)
    assert not findings([old,invalid])['supported_local_findings']


def test_a_scoped_measurement_is_not_an_incident_certificate():
    row = q_payload()
    remote = build_evidence_record(source_kind='service_health',target_service='unseen',
                                   source_id='health',payload={'healthy':False},
                                   observed_at=NOW-timedelta(seconds=999),ingested_at=NOW)
    f = findings([row,remote])
    assert len(f['supported_local_findings']) == 1
    assert f['root_set_status'] == 'INCOMPLETE'
    assert f['complete_explanation'] is None
