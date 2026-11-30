import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.operational_review import collect_evidence, main, parse_value, validate_config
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
