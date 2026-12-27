import asyncio

import pytest
from test_shadow_ml import rows

from backend.evaluation.shadow_ml import digest, fit_artifact
from backend.evaluation.shadow_route_audit import audit_records, read_routes


def test_route_audit_projects_features_and_returns_only_aggregates():
    model, _ = fit_artifact(rows())
    records = [{'route': 'HANDOFF' if i % 2 == 0 else 'RUNBOOK',
                'context_features': {**row['features'], 'private': 'PRIVATE RECORD'}}
               for i, row in enumerate(rows()[:40])]
    result = audit_records(model, digest(model), records)
    assert result['samples'] == 40 and result['shadow_proposals'] == 20
    assert result['shadow_proposals_on_incumbent_handoffs'] == 20
    assert result['promotion_eligible'] is False
    assert 'PRIVATE RECORD' not in str(result) and 'predictions' not in result


def test_empty_or_unsupported_route_data():
    model, _ = fit_artifact(rows())
    assert audit_records(model, digest(model), [])['state'] == 'NO_DATA'
    with pytest.raises(ValueError):
        audit_records(model, digest(model), [{'route': 'UNKNOWN', 'context_features': {}}])


@pytest.mark.parametrize('tenant,limit', [('', 1), ('tenant', 0), ('tenant', 10001), ('tenant', True)])
def test_invalid_scope_rejected_before_database_access(tenant, limit):
    with pytest.raises(ValueError):
        asyncio.run(read_routes(tenant, limit))


@pytest.fixture
def trace_capture():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    provider = TracerProvider(sampler=ALWAYS_ON)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        yield provider.get_tracer('opsblaze'), exporter
    finally:
        provider.shutdown()


def audit_fixture():
    model, _ = fit_artifact(rows())
    records = [{'route': 'HANDOFF' if i % 2 == 0 else 'RUNBOOK', 'context_features': row['features']}
               for i, row in enumerate(rows()[:40])]
    return audit_records(model, digest(model), records)


def test_actual_shadow_report_exports_only_aggregate_diagnostics(trace_capture):
    from backend.evaluation.shadow_route_audit import trace_audit

    tracer, exporter = trace_capture
    report = audit_fixture()
    report['tenant'] = 'PRIVATE TENANT'
    report['predictions'] = ['PRIVATE FEATURES']
    trace_audit(report, tracer=tracer)
    span, = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert span.name == 'opsblaze.ml.shadow_audit'
    assert span.parent is None and not span.events
    assert attrs['opsblaze.shadow.samples'] == 40
    assert attrs['opsblaze.shadow.shadow_proposals'] == 20
    assert attrs['opsblaze.shadow.state'] == 'NO_DRIFT_DETECTED'
    assert len(attrs) == 11
    assert all(value == 0 for key, value in attrs.items() if '.tv.' in key)
    assert 'PRIVATE' not in str(attrs) and report['artifact_sha256'] not in str(attrs)


def test_empty_audit_distinct_from_no_drift(trace_capture):
    from backend.evaluation.shadow_route_audit import trace_audit

    tracer, exporter = trace_capture
    model, _ = fit_artifact(rows())
    trace_audit(audit_records(model, digest(model), []), tracer=tracer)
    span, = exporter.get_finished_spans()
    assert span.attributes == {'opsblaze.component': 'ml', 'opsblaze.shadow.samples': 0,
                               'opsblaze.shadow.state': 'NO_DATA'}


@pytest.mark.parametrize('change', [
    {'samples': True}, {'samples': 0}, {'promotion_eligible': True}, {'drift_state': 'PRIVATE'},
    {'drift_state': 'DRIFT'}, {'shadow_proposals': 41}, {'shadow_proposals_on_incumbent_handoffs': 21},
    {'total_variation': {'private': 1}}, {'state': 'NO_DATA'},
])
def test_invalid_report_never_emits_span(trace_capture, change):
    from backend.evaluation.shadow_route_audit import trace_audit

    tracer, exporter = trace_capture
    with pytest.raises(ValueError):
        trace_audit({**audit_fixture(), **change}, tracer=tracer)
    assert not exporter.get_finished_spans()


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -1, True, 'PRIVATE'])
def test_invalid_drift_value_never_emits_span(trace_capture, value):
    from backend.evaluation.shadow_route_audit import trace_audit

    tracer, exporter = trace_capture
    report = audit_fixture()
    report['total_variation']['target_available'] = value
    with pytest.raises(ValueError):
        trace_audit(report, tracer=tracer)
    assert not exporter.get_finished_spans()


@pytest.mark.parametrize('opt_in,fail,code', [(False, False, 0), (True, False, 0), (True, True, 2)])
def test_cli_trace_requires_opt_in_and_preserves_report(monkeypatch, capsys, opt_in, fail, code):
    import json
    import sys

    from backend.evaluation import shadow_route_audit as audit

    model, _ = fit_artifact(rows())
    pin = digest(model)
    calls = []

    async def read(_tenant, _limit):
        return []

    def publish(report):
        calls.append(report)
        if fail:
            raise RuntimeError('PRIVATE ERROR')

    monkeypatch.setattr(audit, 'read_json', lambda _: model)
    monkeypatch.setattr(audit, 'read_routes', read)
    monkeypatch.setattr(audit, 'publish_trace', publish)
    monkeypatch.setattr(sys, 'argv', ['audit', '--tenant', 'tenant', '--artifact', 'model.json', '--pin', pin]
                        + (['--trace'] if opt_in else []))
    assert audit.main() == code
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report['state'] == 'NO_DATA'
    assert calls == ([report] if opt_in else [])
    assert 'PRIVATE ERROR' not in captured.err
    assert bool(captured.err) == fail
