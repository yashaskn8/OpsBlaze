import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.operational_review import (
    collect_evidence,
    main,
    parse_value,
    validate_config,
)
from backend.prometheus_alerts import latest_snapshot


@pytest.fixture
def monitor():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            self.server.requests.append(url.path)
            if url.path == '/api/v1/alerts':
                data = {"alerts": [{"state": "firing", "activeAt": "2026-11-30T00:00:00Z",
                                    "labels": {"alertname": "Latency", "service": "checkout"}},
                                   {"state": "pending", "activeAt": "2026-11-30T00:00:00Z",
                                    "labels": {"alertname": "Other", "service": "unknown"}}]}
            elif url.path == '/api/v1/query':
                params = parse_qs(url.query)
                query = params['query'][0]
                if query == 'unavailable':
                    self.send_response(503)
                    self.end_headers()
                    return
                result = [] if query == 'missing' else [{"metric": {"private": "hidden"},
                          "value": [float(params['time'][0]), "0.8"]}]
                data = {"resultType": "vector", "result": result}
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"status": "success", "data": data}).encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.requests = []
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def config(url):
    return {"source_id": "monitor", "base_url": url, "services": {"checkout": {
        "latency": {"query": "latency_metric", "threshold": 0.5, "direction": "above"},
        "errors": {"query": "missing", "threshold": 0.1, "direction": "above"},
        "traffic": {"query": "traffic_metric", "threshold": 0.1, "direction": "below"},
        "saturation": {"query": "unavailable", "threshold": 0.9, "direction": "above"}}}}


def test_actual_http_grouping_and_missing_data(monitor):
    server, url = monitor
    report = asyncio.run(collect_evidence(config(url), allow_loopback_http=True))
    evidence = report['service_evidence']
    assert evidence['unmatched_alerts'] == 1
    group = evidence['services']['checkout']
    assert group['firing'] == 1 and group['pending'] == 0
    assert {name: row['state'] for name, row in group['signals'].items()} == {
        'latency': 'BREACHED', 'errors': 'NO_DATA', 'traffic': 'WITHIN_THRESHOLD', 'saturation': 'UNAVAILABLE'}
    assert 'private' not in json.dumps(report) and 'latency_metric' not in json.dumps(report)
    assert server.requests.count('/api/v1/query') == 4


def test_cli_persists_partial_evidence_and_reports_nonzero(monitor, tmp_path, monkeypatch, capsys):
    import sys
    _, url = monitor
    path = tmp_path / 'config.json'
    journal = tmp_path / 'observations.db'
    path.write_text(json.dumps(config(url)))
    monkeypatch.delenv('OPSBLAZE_PROMETHEUS_TOKEN', raising=False)
    monkeypatch.setattr(sys, 'argv', ['review', '--config', str(path), '--journal', str(journal), '--allow-loopback-http'])
    assert main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result['observation'] == latest_snapshot(str(journal), 'monitor')


@pytest.mark.parametrize('bad', [float('nan'), float('inf'), True])
def test_reject_invalid_threshold(bad):
    c = config('https://example.org')
    c['services']['checkout']['latency']['threshold'] = bad
    with pytest.raises(ValueError):
        validate_config(c)


@pytest.mark.parametrize('result', [[[10, '1']], [9, '1'], [10, 'NaN'], [10, 'Inf'], [10, 1]])
def test_reject_invalid_scalar(result):
    with pytest.raises(ValueError):
        parse_value({'status': 'success', 'data': {'resultType': 'scalar', 'result': result}}, 12)


def test_reject_multiseries_and_warnings():
    payload = {'status': 'success', 'data': {'resultType': 'vector', 'result': [{}, {}]}}
    with pytest.raises(ValueError):
        parse_value(payload, 10)
    with pytest.raises(ValueError):
        parse_value({'status': 'success', 'warnings': ['partial'], 'data': {'resultType': 'vector', 'result': []}}, 10)
    assert parse_value({'status': 'success', 'data': {'resultType': 'scalar', 'result': [10, '0.5']}}, 10) == 0.5


def test_loki_metric_integration_and_separate_tenant_header(monitor):
    from datetime import datetime

    class LokiHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            self.server.requests.append((url.path, self.headers.get('X-Scope-OrgID'), self.headers.get('Authorization')))
            params = parse_qs(url.query)
            stamp = datetime.fromisoformat(params['time'][0]).timestamp()
            body = {'status': 'success', 'data': {'resultType': 'vector', 'result': [
                {'metric': {'private': 'PRIVATE LOG LABEL'}, 'value': [stamp, '12']}]}}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *_args):
            pass

    loki = ThreadingHTTPServer(('127.0.0.1', 0), LokiHandler)
    loki.requests = []
    thread = Thread(target=loki.serve_forever, daemon=True)
    thread.start()
    try:
        _, url = monitor
        c = config(url)
        c['loki'] = {'base_url': f'http://127.0.0.1:{loki.server_port}', 'tenant_id': 'customer-a'}
        c['services']['checkout']['loki_errors'] = {'query': 'count_metric', 'threshold': 5, 'direction': 'above'}
        report = asyncio.run(collect_evidence(c, allow_loopback_http=True))
        signal = report['service_evidence']['services']['checkout']['signals']['loki_errors']
        assert signal['source'] == 'loki' and signal['state'] == 'BREACHED' and signal['value'] == 12
        assert loki.requests == [('/loki/api/v1/query', 'customer-a', None)]
        assert 'PRIVATE LOG LABEL' not in json.dumps(report) and 'count_metric' not in json.dumps(report)
        with pytest.raises(ValueError, match='Loki bearer credentials require HTTPS'):
            asyncio.run(collect_evidence(c, loki_token='fixture-only', allow_loopback_http=True))
        assert len(loki.requests) == 1
    finally:
        loki.shutdown()
        thread.join()
        loki.server_close()


def test_loki_config_rejects_cross_tenant_and_unconfigured_signal():
    c = config('https://example.org')
    c['services']['checkout']['loki_errors'] = {'query': 'count_metric', 'threshold': 5, 'direction': 'above'}
    with pytest.raises(ValueError, match='requires Loki'):
        validate_config(c)
    c['loki'] = {'base_url': 'https://logs.example.org', 'tenant_id': 'a|b'}
    with pytest.raises(ValueError, match='one tenant only'):
        validate_config(c)


def test_raw_log_stream_is_not_accepted_as_numeric_evidence():
    with pytest.raises(ValueError, match='unsupported result type'):
        parse_value({'status': 'success', 'data': {'resultType': 'streams', 'result': []}}, 10)


def test_slo_collection_uses_same_query_budget_and_journal(monitor, tmp_path):
    from backend.prometheus_alerts import record_snapshot

    server, url = monitor
    c = config(url)
    c['slos'] = {'checkout': {'objective': 0.99, 'queries': {
        '5m': 'ratio_short', '1h': 'ratio_long', '30m': 'missing', '6h': 'unavailable'}}}
    report = asyncio.run(collect_evidence(c, allow_loopback_http=True))
    slo = report['service_evidence']['services']['checkout']['signals']['slo_burn']
    assert slo['state'] == 'BREACHED' and slo['breached_pairs'] == ['5m/1h']
    assert slo['complete'] is False
    assert slo['windows']['5m']['burn_rate'] == pytest.approx(80)
    assert slo['windows']['30m']['burn_rate'] is None
    assert server.requests.count('/api/v1/query') == 8
    journal = str(tmp_path / 'slo.db')
    record_snapshot(journal, 'monitor', report)
    assert latest_snapshot(journal, 'monitor') == report


@pytest.mark.parametrize('values,expected', [
    ([0.2, 0.01, 0.01, 0.01], 'WITHIN_THRESHOLD'),
    ([0.2, 0.2, None, None], 'BREACHED'),
    ([0.01, 0.01, 0.07, 0.07], 'BREACHED'),
    ([0.01, None, 0.01, 0.01], 'UNAVAILABLE'),
    ([0.01, 1.1, 0.01, 0.01], 'UNAVAILABLE'),
    ([0.01, -0.1, 0.01, 0.01], 'UNAVAILABLE'),
])
def test_slo_pairs_require_sustained_breach_and_valid_ratios(values, expected):
    from backend.operational_review import BURN_WINDOWS, evaluate_slo

    observations = {}
    for (window, threshold), value in zip(BURN_WINDOWS.items(), values, strict=True):
        observations[window] = {'value': value, 'state': 'NO_DATA' if value is None else (
            'BREACHED' if value > (1 - 0.99) * threshold else 'WITHIN_THRESHOLD')}
    assert evaluate_slo(0.99, observations)['state'] == expected


def test_slo_configuration_requires_all_windows_and_respects_query_budget():
    c = config('https://example.org')
    queries = {'5m': 'a', '1h': 'b', '30m': 'c', '6h': 'd'}
    c['slos'] = {'checkout': {'objective': 0.99, 'queries': queries}}
    assert validate_config(c) == c
    c['slos']['checkout']['objective'] = 1
    with pytest.raises(ValueError, match='objective'):
        validate_config(c)
    c['slos']['checkout']['objective'] = 0.99
    c['slos']['checkout']['queries'] = {'5m': 'a'}
    with pytest.raises(ValueError, match='four'):
        validate_config(c)
    c['slos']['checkout']['queries'] = queries
    rules = c['services']['checkout']
    c['services'] = {f'service-{i}': rules for i in range(8)}
    c['slos'] = {service: {'objective': 0.99, 'queries': queries} for service in c['services']}
    with pytest.raises(ValueError, match='total query budget'):
        validate_config(c)


def test_slo_breach_with_missing_window_returns_partial_exit(monitor, tmp_path, monkeypatch, capsys):
    import sys

    _, url = monitor
    c = config(url)
    c['services']['checkout'] = {'latency': c['services']['checkout']['latency']}
    c['slos'] = {'checkout': {'objective': 0.99, 'queries': {
        '5m': 'ratio_short', '1h': 'ratio_long', '30m': 'missing', '6h': 'unavailable'}}}
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(c))
    journal = tmp_path / 'slo.db'
    monkeypatch.delenv('OPSBLAZE_PROMETHEUS_TOKEN', raising=False)
    monkeypatch.setattr(sys, 'argv', ['review', '--config', str(path), '--journal', str(journal), '--allow-loopback-http'])
    assert main() == 2
    evidence = json.loads(capsys.readouterr().out)['observation']['service_evidence']
    assert evidence['services']['checkout']['signals']['slo_burn']['state'] == 'BREACHED'


def test_connected_monitoring_pipeline_uses_actual_http_and_journal(monitor, tmp_path, monkeypatch, capsys):
    import sys

    from backend import alert_triage, monitoring_pipeline

    server, url = monitor
    path = tmp_path / "config.json"
    journal = tmp_path / "observations.db"
    output = tmp_path / "cycle.json"
    path.write_text(json.dumps(config(url)), encoding="utf-8")

    async def forbidden(*args):
        pytest.fail("default monitoring cycle must not contact an AI provider")

    monkeypatch.setattr(alert_triage, "run", forbidden)
    monkeypatch.delenv("OPSBLAZE_PROMETHEUS_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["cycle", "--config", str(path), "--journal", str(journal),
                                      "--output", str(output), "--allow-loopback-http"])
    assert monitoring_pipeline.main() == 2
    result = json.loads(output.read_text(encoding="utf-8"))
    persisted = latest_snapshot(str(journal), "monitor")
    assert result["snapshot_sha256"] == monitoring_pipeline.snapshot_digest(persisted)
    assert result["triage"]["snapshot_sha256"] == result["snapshot_sha256"]
    assert result["triage"]["scope"] == "LOCAL_RULE_TRIAGE"
    assert result["triage"]["decision"] == "REVIEW_FIRING"
    assert result["telemetry_complete"] is False and result["promotion_eligible"] is False
    assert json.loads(capsys.readouterr().out) == result
    assert server.requests.count("/api/v1/query") == 4
