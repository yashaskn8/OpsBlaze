import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from backend.evaluation import shadow_window as window
from backend.evaluation.model_manifest import signing_bytes
from backend.evaluation.shadow_ml import WIDTH, digest


@pytest.fixture
def approval(tmp_path, monkeypatch):
    model = {'schema': 1, 'dataset_sha256': 'b' * 64, 'sklearn_version': 'test',
             'weights': [0] * WIDTH, 'intercept': 0, 'calibration_slope': 1,
             'calibration_intercept': 0, 'threshold': None,
             'baseline': {'target_available': {'1': 1}, 'source_freshness': {'FRESH': 1},
                          'probe_limit': {'2-9': 1}, 'unresolved_effects_on_target': {'0': 1},
                          'disputed_outcomes_on_target': {'0': 1}}}
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    pin = digest(model)
    payload = {'schema_version': 1, 'scope': 'READ_ONLY_SHADOW', 'generation': 4,
               'artifact_sha256': pin, 'dataset_sha256': model['dataset_sha256'],
               'issued_at': 100, 'expires_at': 200}
    artifact, manifest, key = (tmp_path / name for name in ('model.json', 'manifest.json', 'key'))
    artifact.write_text(json.dumps(model))
    manifest.write_text(json.dumps({'payload': payload, 'signature': private.sign(signing_bytes(payload)).hex()}))
    key.write_bytes(public)
    monkeypatch.setattr('backend.evaluation.model_manifest.time.time', lambda: 150)
    return SimpleNamespace(tenant='tenant', limit=40, artifact=artifact, pin=pin, manifest=manifest,
                           public_key=key, key_pin=hashlib.sha256(public).hexdigest(), generation=4, signing_key=private)


@pytest.mark.parametrize('now,expected', [(7320, (3600, 7200)), (10919, (3600, 7200)),
                                          (10920, (7200, 10800))])
def test_settled_utc_windows(now, expected):
    assert window.completed_window(now) == expected


@pytest.mark.parametrize('args', [('', 40, 3600, 7200), ('tenant', True, 3600, 7200),
                                   ('tenant', 10001, 3600, 7200), ('tenant', 40, 1, 3601),
                                   ('tenant', 40, 3600, 10800)])
def test_invalid_query_scope(args):
    with pytest.raises(ValueError):
        window.query_parameters(*args)


def test_query_is_half_open_bounded_and_parameterized():
    params = window.query_parameters('tenant', 40, 3600, 7200)
    assert params['limit'] == 41 and params['start'].timestamp() == 3600 and params['end'].timestamp() == 7200
    sql = str(window.QUERY)
    assert 'created_at >= :start AND created_at < :end' in sql
    assert 'tenant_id = :tenant' in sql and 'decision_no = 1' in sql and 'LIMIT :limit' in sql


@pytest.mark.parametrize('value', [None, 'sqlite+aiosqlite:///fixture', 'postgresql+asyncpg://localhost/db'])
def test_no_application_database_fallback(monkeypatch, value):
    monkeypatch.setenv('OPSBLAZE_DATABASE_URL', 'postgresql+asyncpg://owner@localhost/db')
    monkeypatch.delenv('OPSBLAZE_SHADOW_DATABASE_URL', raising=False)
    if value is not None:
        monkeypatch.setenv('OPSBLAZE_SHADOW_DATABASE_URL', value)
    with pytest.raises(ValueError):
        window.dedicated_url()


def test_explicit_dedicated_url(monkeypatch):
    monkeypatch.setenv('OPSBLAZE_SHADOW_DATABASE_URL', 'postgresql+asyncpg://reader@localhost/db')
    assert window.dedicated_url().username == 'reader'


@pytest.mark.parametrize('mode', ['empty', 'observed', 'invalid_signature', 'expired_after_read', 'overflow'])
@pytest.mark.parametrize('replay_end', [None, 3600])
def test_signed_window_contract(approval, monkeypatch, mode, replay_end):
    called = []
    if mode == 'invalid_signature':
        approval.generation = 5

    async def reader(*args):
        called.append(args)
        if mode == 'expired_after_read':
            monkeypatch.setattr('backend.evaluation.model_manifest.time.time', lambda: 200)
        record = {'route': 'HANDOFF', 'context_features': {'target_available': True,
                  'source_freshness': 'FRESH', 'probe_limit': 2, 'unresolved_effects_on_target': 0,
                  'disputed_outcomes_on_target': 0}}
        return [record] * (41 if mode == 'overflow' else 40 if mode == 'observed' else 0)

    options = {} if replay_end is None else {'replay_end': replay_end}
    call = window.run_window(approval, reader=reader, clock=lambda: 7320, **options)
    expected = (3600, 7200) if replay_end is None else (0, 3600)
    if mode in ('invalid_signature', 'expired_after_read', 'overflow'):
        with pytest.raises(ValueError):
            asyncio.run(call)
    else:
        report = asyncio.run(call)
        assert report['promotion_eligible'] is False and report['manifest_verified'] is True
        assert (report['window_start'], report['window_end']) == expected
        assert report.get('replay_requested', False) is (replay_end is not None)
        assert report['state'] == ('OBSERVED' if mode == 'observed' else 'NO_DATA')
        assert report['approval_issued_at'] == 100 and report['approval_expires_at'] == 200
        assert 'tenant' not in report
    assert called == ([] if mode == 'invalid_signature' else [('tenant', 40, *expected)])


@pytest.mark.parametrize('mode', ['success', 'privileged', 'overflow'])
def test_reader_transaction_and_disposal(monkeypatch, mode):
    from contextlib import asynccontextmanager

    events = []
    rows = [('HANDOFF', {})] * (2 if mode == 'overflow' else 1)

    class Connection:
        async def execute(self, statement, params=None):
            events.append(str(statement))
            if params is not None:
                assert params['limit'] == 2 and params['tenant'] == 'tenant'
                return SimpleNamespace(all=lambda: rows)

        async def scalar(self, statement):
            events.append('role check')
            assert 'rolbypassrls' in str(statement)
            return mode != 'privileged'

    class Engine:
        @asynccontextmanager
        async def begin(self):
            yield Connection()

        async def dispose(self):
            events.append('dispose')

    monkeypatch.setenv('OPSBLAZE_SHADOW_DATABASE_URL', 'postgresql+asyncpg://reader@localhost/db')
    monkeypatch.setattr(window, 'create_async_engine', lambda *args, **kwargs: Engine())
    if mode == 'success':
        assert asyncio.run(window.read_window('tenant', 1, 3600, 7200)) == [{'route': 'HANDOFF', 'context_features': {}}]
    else:
        with pytest.raises(ValueError):
            asyncio.run(window.read_window('tenant', 1, 3600, 7200))
    assert events[:3] == ['SET TRANSACTION READ ONLY', "SET LOCAL statement_timeout = '10s'", 'role check']
    assert events[-1] == 'dispose'
    assert any('SELECT route, context_features' in event for event in events) == (mode != 'privileged')


def test_timer_uses_signed_one_shot_and_no_catchup():
    from configparser import ConfigParser
    from pathlib import Path

    directory = Path(__file__).resolve().parents[1] / 'deploy/systemd/examples'
    service = ConfigParser(interpolation=None, strict=False)
    service.optionxform = str
    service.read(directory / 'opsblaze-shadow-audit.service')
    timer = ConfigParser(interpolation=None)
    timer.optionxform = str
    timer.read(directory / 'opsblaze-shadow-audit.timer')
    command = service['Service']['ExecStart']
    assert service['Service']['Type'] == 'oneshot'
    assert service['Service']['User'] == 'opsblaze-shadow'
    assert service['Service']['EnvironmentFile'] == '/etc/opsblaze/shadow.env'
    assert service['Service']['NoNewPrivileges'] == 'true'
    assert service['Service']['ProtectSystem'] == 'strict'
    assert 'backend.evaluation.shadow_window' in command
    assert all(flag in command for flag in ('--pin', '--manifest', '--key-pin', '--generation', '--trace'))
    assert timer['Timer']['OnCalendar'] == '*-*-* *:03:00 UTC'
    assert timer['Timer']['Persistent'] == 'false'
    assert timer['Timer']['Unit'] == 'opsblaze-shadow-audit.service'


@pytest.mark.parametrize('end,expected', [(108000, (104400, 108000)), (21600, (18000, 21600)),
                                         (3600, (0, 3600))])
def test_replay_window_bounds(end, expected):
    now = 3720 if end == 3600 else 108120
    assert window.completed_window(now, replay_end=end) == expected


@pytest.mark.parametrize('end', [18000, 108001, 111600, 0, -3600, True, 21600.0, '21600'])
def test_replay_rejects_invalid_or_unsettled_window(end):
    with pytest.raises(ValueError, match='invalid replay window end'):
        window.completed_window(108120, replay_end=end)


def test_invalid_replay_rejected_before_reader_or_artifact(approval):
    async def reader(*args):
        pytest.fail('invalid replay must not read data')

    approval.artifact = 'missing-artifact'
    with pytest.raises(ValueError, match='invalid replay window end'):
        asyncio.run(window.run_window(approval, reader=reader, clock=lambda: 7320, replay_end=10800))


@pytest.mark.parametrize('trace', [False, True])
def test_replay_cli_local_only(monkeypatch, capsys, trace):
    import sys

    arguments = ['shadow_window', '--tenant', 'tenant', '--artifact', 'model.json',
                 '--pin', 'pin', '--manifest', 'manifest.json', '--public-key', 'key',
                 '--key-pin', 'pin', '--generation', '4', '--replay-end', '3600']
    if trace:
        arguments.append('--trace')
    monkeypatch.setattr(sys, 'argv', arguments)
    calls = []

    async def run(args, *, replay_end):
        calls.append((args.tenant, replay_end))
        return {'promotion_eligible': False}

    monkeypatch.setattr(window, 'run_window', run)
    monkeypatch.setattr(window, 'publish_trace', lambda report: pytest.fail('historical trace must not be exported'))
    if trace:
        with pytest.raises(SystemExit) as exc:
            window.main()
        assert exc.value.code == 2 and not calls
        assert 'historical replay is local-only' in capsys.readouterr().err
    else:
        assert window.main() == 0 and calls == [('tenant', 3600)]
        assert json.loads(capsys.readouterr().out)['promotion_eligible'] is False


def test_signed_window_inference_connects_to_trace_and_coverage(approval):
    async def reader(*args):
        return []

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    from backend.evaluation.shadow_coverage import coverage
    from backend.evaluation.shadow_route_audit import trace_audit

    provider = TracerProvider(sampler=ALWAYS_ON)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer('opsblaze')
    result = asyncio.run(window.run_window(approval, reader=reader, clock=lambda: 7320))
    trace_audit(result, tracer=tracer)
    span, = exporter.get_finished_spans()
    assert span.attributes['opsblaze.shadow.window_start'] == 3600
    assert span.attributes['opsblaze.shadow.window_end'] == 7200
    assert span.attributes['opsblaze.shadow.state'] == 'NO_DATA'
    assert approval.pin not in str(span.attributes) and approval.tenant not in str(span.attributes)
    observed = coverage([result], start=0, end=7200, pin=approval.pin, generation=4, now=7320)
    assert observed['missing_scheduled_ends'] == [3600]
    replay = asyncio.run(window.run_window(approval, reader=reader, clock=lambda: 7320, replay_end=3600))
    with pytest.raises(ValueError):
        trace_audit(replay, tracer=tracer)
    assert len(exporter.get_finished_spans()) == 1
    recovered = coverage([result, replay], start=0, end=7200, pin=approval.pin, generation=4, now=7320)
    assert recovered['missing_scheduled_ends'] == [3600] and recovered['unobserved_ends'] == []

    provider.shutdown()


@pytest.mark.parametrize('change', ['renewed', 'rotated', 'unchanged'])
def test_approval_lifetime_pinned_across_inference(approval, change):
    async def reader(*args):
        if change != 'unchanged':
            payload = json.loads(approval.manifest.read_text())['payload']
            if change == 'renewed':
                payload['expires_at'] = 250
            else:
                payload['generation'] = 5
            replacement = approval.manifest.with_suffix('.new')
            replacement.write_text(json.dumps({'payload': payload, 'signature':
                approval.signing_key.sign(signing_bytes(payload)).hex()}))
            replacement.replace(approval.manifest)
        return []

    call = window.run_window(approval, reader=reader, clock=lambda: 7320)
    if change == 'unchanged':
        assert asyncio.run(call)['approval_expires_at'] == 200
    else:
        with pytest.raises(ValueError):
            asyncio.run(call)


def test_approval_preflight_no_database(approval, monkeypatch):
    monkeypatch.setattr(window, 'dedicated_url', lambda: pytest.fail('database access'))
    assert window.approval_preflight(approval) == {
        'scope': 'READ_ONLY_SHADOW_APPROVAL', 'promotion_eligible': False,
        'manifest_verified': True, 'model_generation': 4, 'artifact_sha256': approval.pin,
        'approval_issued_at': 100, 'approval_expires_at': 200}
    monkeypatch.setattr('backend.evaluation.model_manifest.time.time', lambda: 200)
    with pytest.raises(ValueError, match='validity'):
        window.approval_preflight(approval)


@pytest.mark.parametrize('extra,code', [([], 0), (['--trace'], 2), (['--replay-end', '3600'], 2)])
def test_approval_preflight_cli(approval, monkeypatch, capsys, extra, code):
    import sys

    args = ['shadow_window', '--tenant', approval.tenant, '--artifact', str(approval.artifact),
            '--pin', approval.pin, '--manifest', str(approval.manifest), '--public-key', str(approval.public_key),
            '--key-pin', approval.key_pin, '--generation', '4', '--check-approval']
    monkeypatch.setattr(sys, 'argv', args + extra)
    monkeypatch.setattr(window, 'dedicated_url', lambda: pytest.fail('database access'))
    monkeypatch.setattr(window, 'publish_trace', lambda report: pytest.fail('trace export'))
    if code:
        with pytest.raises(SystemExit) as exc:
            window.main()
        assert exc.value.code == code
    else:
        assert window.main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result['approval_expires_at'] == 200 and result['promotion_eligible'] is False
