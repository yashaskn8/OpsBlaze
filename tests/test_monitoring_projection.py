from copy import deepcopy

import pytest

from backend.monitoring_pipeline import snapshot_digest
from backend.monitoring_projection import identifier, project


def fixture():
    observation = {'schema_version': 1, 'source': 'prometheus_active_alerts',
                   'observed_at': '2026-11-30T00:00:00+00:00',
                   'alerts': [{'state': 'firing', 'labels': {'service': 'private-service'}}],
                   'service_evidence': {'version': 1, 'unmatched_alerts': 0, 'services': {
                       'private-service': {'firing': 1, 'pending': 0, 'signals': {
                           'latency': {'source': 'prometheus', 'query_sha256': 'a'*64,
                                       'state': 'BREACHED', 'value': 2, 'threshold': 1, 'direction': 'above'}}}}}}
    pin = snapshot_digest(observation)
    cycle = {'scope': 'READ_ONLY_MONITORING_CYCLE', 'snapshot_sha256': pin,
             'telemetry_complete': True, 'promotion_eligible': False, 'triage': {
                 'scope': 'LOCAL_RULE_TRIAGE', 'status': 'COMPLETED', 'decision': 'REVIEW_FIRING',
                 'snapshot_sha256': pin, 'trace': ['PRIVATE TRACE']}}
    return observation, cycle


def test_summary_is_anonymous():
    observation, cycle = fixture()
    stamp, summary = project(observation, cycle)
    assert stamp.isoformat() == observation['observed_at']
    assert summary.firing == summary.breached == 1
    assert summary.telemetry_complete and summary.promotion_eligible is False
    assert 'private-service' not in summary.model_dump_json()
    assert 'PRIVATE TRACE' not in summary.model_dump_json()
    assert 'query_sha256' not in summary.model_dump_json()


@pytest.mark.parametrize('field,value', [('snapshot_sha256', '0'*64), ('telemetry_complete', False), ('promotion_eligible', True)])
def test_cycle_mismatch(field, value):
    observation, cycle = fixture()
    cycle[field] = value
    with pytest.raises(ValueError):
        project(observation, cycle)


@pytest.mark.parametrize('decision,status', [('NO_ACTIVE_ALERTS', 'COMPLETED'), ('ABSTAIN', 'COMPLETED'), ('REVIEW_FIRING', 'FAILED_CLOSED')])
def test_local_decision_mismatch(decision, status):
    observation, cycle = fixture()
    cycle['triage'].update(decision=decision, status=status)
    with pytest.raises(ValueError):
        project(observation, cycle)


def test_failed_model_observation_retained_as_abstention():
    observation, cycle = fixture()
    cycle['triage'].update(scope='READ_ONLY_OPERATOR_TRIAGE', decision='ABSTAIN', status='FAILED_CLOSED')
    _, summary = project(observation, cycle)
    assert summary.status == 'FAILED_CLOSED' and summary.decision == 'ABSTAIN'


def test_invalid_numeric_evidence_rejected_even_if_digest_matches():
    observation, cycle = fixture()
    observation = deepcopy(observation)
    observation['service_evidence']['services']['private-service']['signals']['latency']['value'] = 0
    pin = snapshot_digest(observation)
    cycle['snapshot_sha256'] = cycle['triage']['snapshot_sha256'] = pin
    with pytest.raises(ValueError):
        project(observation, cycle)


@pytest.mark.parametrize('value', ['', 'other/tenant', 'a'*65, None, True])
def test_invalid_identity(value):
    with pytest.raises(ValueError):
        identifier(value)


@pytest.mark.parametrize("change", [
    {"firing": 5000, "pending": 1}, {"unmatched": 2},
    {"incomplete": 1}, {"decision": "NO_ACTIVE_ALERTS"},
    {"status": "FAILED_CLOSED"}, {"decision": "ABSTAIN"},
    {"promotion_eligible": 0}, {"promotion_eligible": True},
    {"review_kind": "READ_ONLY_OPERATOR_TRIAGE", "status": "FAILED_CLOSED"},
])
def test_stored_summary_revalidation(change):
    from backend.monitoring_projection import MonitoringSummary

    _, summary = project(*fixture())
    with pytest.raises(ValueError):
        MonitoringSummary.model_validate({**summary.model_dump(), **change})


def test_stored_partial_breach_and_model_abstention_remain_valid():
    from backend.monitoring_projection import MonitoringSummary

    _, summary = project(*fixture())
    data = {**summary.model_dump(), "firing": 0, "incomplete": 1, "telemetry_complete": False,
            "decision": "REVIEW_METRICS"}
    assert MonitoringSummary.model_validate(data).decision == "REVIEW_METRICS"
    assert MonitoringSummary.model_validate({**data, "review_kind": "READ_ONLY_OPERATOR_TRIAGE",
                                              "decision": "ABSTAIN"}).decision == "ABSTAIN"
