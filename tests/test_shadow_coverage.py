import json

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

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
    provider = TracerProvider(sampler=ALWAYS_ON)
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


def journal_entry(end, cursor, **changes):
    return {'_SYSTEMD_UNIT': 'opsblaze-shadow-audit.service', '_UID': '1001',
            '_TRANSPORT': 'stdout', '__CURSOR': cursor,
            'MESSAGE': json.dumps(report(end)), **changes}


def write_journal(tmp_path, entries):
    path = tmp_path / 'journal.jsonl'
    path.write_text(''.join(json.dumps(entry) + '\n' for entry in entries))
    return path


def test_journal_source_distinguishes_gap_failure_and_duplicate(tmp_path):
    from backend.evaluation.shadow_coverage import read_journal

    entries = [journal_entry(3600, 'one'), journal_entry(3600, 'two'),
               journal_entry(7200, 'three', MESSAGE='Signed hourly shadow audit unavailable.'),
               journal_entry(14400, 'four')]
    result = inspect(read_journal(write_journal(tmp_path, entries), 1001))
    assert result['scheduled_hours'] == 2
    assert result['missing_scheduled_ends'] == [7200, 10800]
    assert result['duplicate_scheduled_ends'] == [3600]


@pytest.mark.parametrize('changes', [
    {'_SYSTEMD_UNIT': 'other.service'}, {'_UID': '1002'}, {'_UID': ['1001']},
    {'_TRANSPORT': 'journal'}, {'__CURSOR': ''}, {'MESSAGE': ['unexpected']},
    {'MESSAGE': '{"state":"NO_DATA","state":"OBSERVED"}'}, {'MESSAGE': 'other log'},
])
def test_journal_rejects_ambiguous_or_wrong_stream(tmp_path, changes):
    from backend.evaluation.shadow_coverage import read_journal

    with pytest.raises(ValueError):
        read_journal(write_journal(tmp_path, [journal_entry(3600, 'one', **changes)]), 1001)


def test_journal_rejects_duplicate_cursor_and_oversized_line(tmp_path, monkeypatch):
    from backend.evaluation import shadow_coverage as module

    path = write_journal(tmp_path, [journal_entry(3600, 'one'), journal_entry(7200, 'one')])
    with pytest.raises(ValueError, match='cursor'):
        module.read_journal(path, 1001)
    monkeypatch.setattr(module, 'MAX_JOURNAL_LINE', 32)
    with pytest.raises(ValueError, match='size limit'):
        module.read_journal(path, 1001)


def test_journal_rejects_entry_and_total_size_limits(tmp_path, monkeypatch):
    from backend.evaluation import shadow_coverage as module

    path = write_journal(tmp_path, [journal_entry(3600, 'one'), journal_entry(7200, 'two')])
    monkeypatch.setattr(module, 'MAX_JOURNAL_ENTRIES', 1)
    with pytest.raises(ValueError):
        module.read_journal(path, 1001)
    monkeypatch.setattr(module, 'MAX_JOURNAL_ENTRIES', 4)
    monkeypatch.setattr(module, 'MAX_JOURNAL_BYTES', path.stat().st_size - 1)
    with pytest.raises(ValueError, match='size limit'):
        module.read_journal(path, 1001)


@pytest.mark.parametrize('uid', [0, -1, True, '1001', 2**32 - 1])
def test_journal_requires_nonroot_uid(tmp_path, uid):
    from backend.evaluation.shadow_coverage import read_journal

    with pytest.raises(ValueError, match='UID'):
        read_journal(tmp_path / 'absent', uid)


def test_journal_cli_reports_missing_hours(tmp_path, monkeypatch, capsys):
    import sys

    path = write_journal(tmp_path, [journal_entry(3600, 'one')])
    monkeypatch.setattr(sys, 'argv', ['shadow_coverage', '--journal-input', str(path), '--journal-uid', '1001',
                                    '--start', '0', '--end', '14400', '--pin', PIN, '--generation', '4'])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)['missing_scheduled_ends'] == [7200, 10800, 14400]
