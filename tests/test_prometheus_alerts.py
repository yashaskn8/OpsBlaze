import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from backend.prometheus_alerts import MAX_BYTES, collect, endpoint, normalize


def payload():
    return {"status": "success", "data": {"alerts": [{
        "state": "firing", "activeAt": "2026-11-30T10:00:00+05:30",
        "labels": {"alertname": "HighLatency", "severity": "warning", "private": "hidden"},
        "annotations": {"description": "untrusted text"},
    }]}}


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.paths.append(self.path)
            if self.server.redirect:
                self.send_response(302)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            try:
                self.wfile.write(self.server.body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_args):
            pass

    instance = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    instance.paths = []
    instance.redirect = False
    instance.body = json.dumps(payload()).encode()
    thread = Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        yield instance, f"http://127.0.0.1:{instance.server_port}"
    finally:
        instance.shutdown()
        thread.join()
        instance.server_close()


def test_real_http_and_minimal_projection(server):
    instance, url = server
    report = asyncio.run(collect(url, allow_loopback_http=True))
    assert instance.paths == ["/api/v1/alerts"]
    assert report["alerts"] == [{"labels": {"alertname": "HighLatency", "severity": "warning"},
                                 "state": "firing", "active_at": "2026-11-30T04:30:00+00:00"}]


def test_redirect_not_followed(server):
    instance, url = server
    instance.redirect = True
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(collect(url, allow_loopback_http=True))
    assert instance.paths == ["/api/v1/alerts"]


def test_oversized_response_rejected(server):
    instance, url = server
    instance.body = b"x" * (MAX_BYTES + 1)
    with pytest.raises(ValueError, match="size limit"):
        asyncio.run(collect(url, allow_loopback_http=True))


def test_plaintext_credentials_rejected_before_network(server):
    instance, url = server
    with pytest.raises(ValueError, match="credentials require HTTPS"):
        asyncio.run(collect(url, token="secret", allow_loopback_http=True))
    assert instance.paths == []


@pytest.mark.parametrize("url", ["http://example.com", "https://u:p@example.com", "https://example.com?x=1"])
def test_unsafe_configuration(url):
    with pytest.raises(ValueError):
        endpoint(url, True)


def test_malformed_not_empty_success():
    bad = payload()
    bad["data"]["alerts"][0]["activeAt"] = "not-a-time"
    with pytest.raises(ValueError):
        normalize(bad)
    assert normalize({"status": "success", "data": {"alerts": []}}) == []



def test_journal_persists_and_replays_real_http_observation(server, tmp_path):
    from backend.prometheus_alerts import latest_snapshot, record_snapshot

    _, url = server
    path = str(tmp_path / "alerts.db")
    report = asyncio.run(collect(url, allow_loopback_http=True))
    assert record_snapshot(path, "source-a", report) == record_snapshot(path, "source-a", report)
    assert latest_snapshot(path, "source-a") == report
    with pytest.raises(ValueError, match="no observation"):
        latest_snapshot(path, "source-b")


def test_journal_retention_and_exact_snapshot_dedup(tmp_path):
    import sqlite3

    from backend.prometheus_alerts import (
        JOURNAL_RETENTION,
        latest_snapshot,
        record_snapshot,
    )

    path = str(tmp_path / "alerts.db")
    record_snapshot(path, "other", {"alerts": []})
    for n in range(JOURNAL_RETENTION + 2):
        record_snapshot(path, "main", {"observation": n})
    report = {"observation": JOURNAL_RETENTION + 1}
    record_snapshot(path, "main", report)
    assert latest_snapshot(path, "main") == report
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM alert_snapshots WHERE source_id='main'").fetchone()[0] == JOURNAL_RETENTION
        assert conn.execute("SELECT count(*) FROM alert_snapshots WHERE source_id='other'").fetchone()[0] == 1


def test_journal_detects_corruption_and_invalid_source(tmp_path):
    import sqlite3

    from backend.prometheus_alerts import latest_snapshot, record_snapshot

    path = str(tmp_path / "alerts.db")
    with pytest.raises(ValueError, match="source ID"):
        record_snapshot(path, "bad source", {})
    record_snapshot(path, "main", {"alerts": []})
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE alert_snapshots SET body='{}'")
    with pytest.raises(ValueError, match="digest mismatch"):
        latest_snapshot(path, "main")


def test_cli_persists_only_success_and_latest_is_offline(server, tmp_path, monkeypatch, capsys):
    import sys

    from backend.prometheus_alerts import main

    instance, url = server
    path = str(tmp_path / "alerts.db")
    common = ["--journal", path, "--source-id", "source-a"]
    monkeypatch.delenv("OPSBLAZE_PROMETHEUS_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["collector", *common, "--base-url", url, "--allow-loopback-http"])
    assert main() == 0
    first = json.loads(capsys.readouterr().out)
    instance.redirect = True
    assert main() == 1
    assert not capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["collector", *common, "--latest"])
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == first
    assert len(instance.paths) == 2


@pytest.mark.parametrize('raw', ['{"status":"error","status":"success"}', '{"x":NaN}', '{"x":1e999}', '[' * 65 + ']' * 65])
def test_strict_json_rejects_ambiguous_and_deep_payloads(raw):
    from backend.prometheus_alerts import strict_json_loads

    with pytest.raises(ValueError):
        strict_json_loads(raw)


def test_journal_rejects_links_and_unsafe_permissions(tmp_path):
    import os

    from backend.prometheus_alerts import latest_snapshot, record_snapshot

    path = tmp_path / 'journal.db'
    record_snapshot(str(path), 'monitor', {'alerts': []})
    if os.name == 'posix':
        path.chmod(0o644)
        with pytest.raises(ValueError, match='private'):
            latest_snapshot(str(path), 'monitor')
        path.chmod(0o600)
        alias = tmp_path / 'alias.db'
        alias.symlink_to(path)
        with pytest.raises(ValueError, match='regular file'):
            latest_snapshot(str(alias), 'monitor')
        alias.unlink()
    alias = tmp_path / 'hardlink.db'
    os.link(path, alias)
    with pytest.raises(ValueError, match='extra links'):
        record_snapshot(str(path), 'monitor', {'alerts': []})


def test_journal_size_limit_on_write_and_read(tmp_path):
    import sqlite3

    from backend.prometheus_alerts import (
        MAX_JOURNAL_BYTES,
        latest_snapshot,
        record_snapshot,
    )

    path = str(tmp_path / 'journal.db')
    with pytest.raises(ValueError, match='size limit'):
        record_snapshot(path, 'monitor', {'oversized': 'x' * MAX_JOURNAL_BYTES})
    assert not (tmp_path / 'journal.db').exists()
    record_snapshot(path, 'monitor', {'alerts': []})
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE alert_snapshots SET body = ?', ('x' * (MAX_JOURNAL_BYTES + 1),))
    with pytest.raises(ValueError, match='oversized'):
        latest_snapshot(path, 'monitor')


def test_read_only_journal_missing_does_not_create_file(tmp_path):
    from backend.prometheus_alerts import latest_snapshot

    path = tmp_path / 'missing.db'
    with pytest.raises(ValueError, match='not found'):
        latest_snapshot(str(path), 'monitor')
    assert not path.exists()
