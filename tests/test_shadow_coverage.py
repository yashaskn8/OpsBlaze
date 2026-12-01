import json

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend.evaluation.shadow_coverage import coverage, main
from backend.evaluation.shadow_route_audit import trace_audit


PIN = 'a' * 64


def report(end, **changes):
    return {'scope': 'READ_ONLY_ROUTE_AUDIT', 'promotion_eligible': False,
            'artifact_sha256': PIN, 'manifest_verified': True, 'model_generation': 4,
            'window_start': end - 3600, 'window_end': end, 'samples': 0, 'state': 'NO_DATA', **changes}


def inspect(reports, **changes):
    return coverage(reports, **({'start': 0, 'end': 14400, 'pin': PIN, 'generation': 4,
                                'now': 14520} | changes))


def test_coverage_separates_no_data_missing_replays_duplicates():
    result = inspect([report(14400), report(3600), report(3600), report(7200, replay_requested=True)])
    assert result['promotion_eligible'] is False
    assert result['expected_hours'] == 4 and result['scheduled_hours'] == 2
    assert result['missing_scheduled_ends'] == [7200, 10800]
    assert result['replayed_ends'] == [7200]
    assert result['unobserved_ends'] == [10800]
    assert result['duplicate_scheduled_ends'] == [3600]
    assert inspect([])['unobserved_ends'] == [3600, 7200, 10800, 14400]


@pytest.mark.parametrize('change', [
    {'promotion_eligible': True}, {'manifest_verified': False}, {'model_generation': True},
    {'artifact_sha256': 'b' * 64}, {'window_end': 3601}, {'window_start': False},
    {'samples': True}, {'state': 'OBSERVED'}, {'replay_requested': False},
    {'scope': 'OTHER'}, {'window_start': 14400, 'window_end': 18000},
])
def test_invalid_report_rejected(change):
    with pytest.raises(ValueError):
        inspect([report(3600) | change])


@pytest.mark.parametrize('change', [{'end': 18000}, {'start': 1}, {'start': True},
                                    {'generation': False}, {'pin': 'x'}, {'end': 169 * 3600, 'now': 170 * 3600}])
def test_invalid_coverage_scope(change):
    with pytest.raises(ValueError):
        inspect([], **change)


@pytest.mark.parametrize('records,expected', [([3600, 7200, 10800, 14400], 0), ([3600], 1), ([3600, 3600], 1)])
def test_coverage_cli(tmp_path, monkeypatch, capsys, records, expected):
    import sys
    path = tmp_path / 'reports.json'
    path.write_text(json.dumps([report(end) for end in records]))
    monkeypatch.setattr(sys, 'argv', ['shadow_coverage', '--input', str(path), '--start', '0', '--end', '14400',
                                    '--pin', PIN, '--generation', '4'])
    assert main() == expected
    assert json.loads(capsys.readouterr().out)['promotion_eligible'] is False


@pytest.fixture
def tracer_exporter():
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        yield provider.get_tracer('opsblaze'), exporter
    finally:
        provider.shutdown()


@pytest.mark.parametrize('change', [{'window_start': True}, {'window_end': 3601}, {'manifest_verified': False},
                                    {'model_generation': True}, {'replay_requested': True}])
def test_invalid_window_metadata_never_exports(tracer_exporter, change):
    tracer, exporter = tracer_exporter
    with pytest.raises(ValueError):
        trace_audit(report(3600) | change, tracer=tracer)
    assert not exporter.get_finished_spans()
