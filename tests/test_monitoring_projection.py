from copy import deepcopy
from hashlib import sha256

import pytest

from backend.monitoring_pipeline import snapshot_digest
from backend.monitoring_projection import (
    REPOLENS_HTTP_SUCCESS_RULE,
    identifier,
    project,
)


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


@pytest.mark.parametrize("value,approved,expected", [
    (0, True, 0), (1, True, 1), (0.8, True, None), (None, True, None), (1, False, None),
])
def test_repolens_witness_requires_observed_responses_from_pinned_query(value, approved, expected):
    observation, cycle = fixture()
    state = "NO_DATA" if value is None else "BREACHED" if value < 0.5 else "WITHIN_THRESHOLD"
    decision = {"NO_DATA": "INSUFFICIENT_TELEMETRY", "BREACHED": "REVIEW_METRICS",
                "WITHIN_THRESHOLD": "NO_ACTIVE_ALERTS"}[state]
    rule = REPOLENS_HTTP_SUCCESS_RULE
    query = rule["query"] if approved else "arbitrary_traffic"
    observation["alerts"] = []
    observation["service_evidence"]["services"] = {"backend": {
        "firing": 0, "pending": 0, "signals": {"traffic": {
            "source": "prometheus", "query_sha256": sha256(query.encode()).hexdigest(),
            "state": state, "value": value, "threshold": rule["threshold"], "direction": rule["direction"],
        }},
    }}
    cycle["telemetry_complete"] = value is not None
    cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(observation)
    cycle["triage"]["decision"] = decision
    assert project(observation, cycle)[1].repolens_http_success == expected


def test_dashboard_projects_configured_request_rate_and_saturation():
    observation, cycle = fixture()
    observation['service_evidence']['dashboard'] = {'private-service': {
        'region': 'Other', 'measurements': {'requests_per_second': 12.5, 'saturation_ratio': 0.4},
    }}
    cycle['snapshot_sha256'] = cycle['triage']['snapshot_sha256'] = snapshot_digest(observation)
    _, summary = project(observation, cycle)
    assert summary.dashboard[0].requests_per_second == 12.5
    assert summary.dashboard[0].saturation_ratio == 0.4
    assert 'private-service' not in summary.model_dump_json()


def test_new_measurements_preserve_missing_legacy_fields_and_reject_invalid_values():
    from backend.dashboard_projection import DashboardService, bounded_measurement

    legacy = {'slot': 1, 'region': 'Other', 'state': 'UNKNOWN', 'firing': 0, 'pending': 0, 'p50_ms': None,
                  'p95_ms': None, 'p99_ms': None, 'error_ratio_1h': None, 'availability_7d': None,
                  'slo_objective': None, 'slo_state': None, 'slo_burn_1h': None, 'slo_burn_6h': None}
    record = DashboardService.model_validate(legacy)
    assert record.requests_per_second is None and record.saturation_ratio is None
    assert bounded_measurement('requests_per_second', 0) == 0
    assert bounded_measurement('requests_per_second', -1) is None
    assert bounded_measurement('saturation_ratio', 1.01) is None
    with pytest.raises(ValueError):
        DashboardService.model_validate({**legacy, 'saturation_ratio': 1.01})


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


@pytest.mark.parametrize("measurements", [
    {"p50_ms": 90, "p95_ms": 20},
    {"p50_ms": 90, "p99_ms": 20},
    {"p95_ms": 90, "p99_ms": 20},
    {"p50_ms": 90, "p95_ms": -1, "p99_ms": 20},
])
def test_dashboard_drops_conflicting_partial_latency_percentiles(measurements):
    observation, cycle = fixture()
    observation["service_evidence"]["dashboard"] = {
        "private-service": {"region": "Other", "measurements": {
            **measurements, "requests_per_second": 12,
        }},
    }
    cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(observation)
    row = project(observation, cycle)[1].dashboard[0]
    assert (row.p50_ms, row.p95_ms, row.p99_ms) == (None, None, None)
    assert row.requests_per_second == 12


def test_dashboard_preserves_consistent_partial_latency_percentiles():
    observation, cycle = fixture()
    observation["service_evidence"]["dashboard"] = {
        "private-service": {"region": "Other", "measurements": {"p50_ms": 20, "p99_ms": 90}},
    }
    cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(observation)
    row = project(observation, cycle)[1].dashboard[0]
    assert (row.p50_ms, row.p95_ms, row.p99_ms) == (20, None, 90)


def test_dashboard_model_rejects_conflicting_partial_latency_percentiles():
    from backend.dashboard_projection import DashboardService

    observation, cycle = fixture()
    observation["service_evidence"]["dashboard"] = {
        "private-service": {"region": "Other", "measurements": {}},
    }
    cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(observation)
    row = project(observation, cycle)[1].dashboard[0].model_dump()
    with pytest.raises(ValueError, match="inconsistent latency percentiles"):
        DashboardService.model_validate({**row, "p50_ms": 90, "p99_ms": 20})
