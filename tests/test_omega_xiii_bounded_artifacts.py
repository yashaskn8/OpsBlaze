"""No sockets, external data or live services: use only inert public-source-shaped fixtures."""

import json
import subprocess
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest

from scripts import historical_evidence_io as io
from scripts import index_ci_evidence as ci


class LocalResponse(BytesIO):
    def __init__(self, data, length=None, status=200):
        super().__init__(data)
        self.status = status
        self.headers = {} if length is None else {"Content-Length": str(length)}


@pytest.mark.parametrize(
    "data,stated,status,limit,expected",
    [
        (b"abc", "3", 200, 3, b"abc"),
        (b"abc", None, 200, 3, b"abc"),
        (b"ab", "3", 200, 3, None),
        (b"abcd", None, 200, 3, None),
        (b"abc", "5", 200, 3, None),
        (b"a", "bad", 200, 3, None),
        (b"ab", 2, 206, 3, None),
        (b"", None, 200, 3, None),
    ],
)
def test_acquisition_limits_for_declared_and_streamed_responses(
    monkeypatch, data, stated, status, limit, expected
):
    monkeypatch.setattr(
        io, "open_source", lambda *args: LocalResponse(data, stated, status)
    )
    kwargs = {"agent": "offline test", "timeout": 1, "limit": limit}
    if expected is None:
        with pytest.raises(ValueError):
            io.read_source("https://api.osv.dev/local-fixture", **kwargs)
    else:
        assert io.read_source("https://api.osv.dev/local-fixture", **kwargs) == expected


def test_partial_download_never_replaces_an_existing_valid_artifact(
    tmp_path, monkeypatch
):
    path = tmp_path / "observations"
    path.write_bytes(b"prior complete fixture")
    monkeypatch.setattr(io, "open_source", lambda *args: LocalResponse(b"abc", 4))
    with pytest.raises(ValueError, match="incomplete"):
        io.download_source("fixture", path, agent="unit", timeout=1)
    assert path.read_bytes() == b"prior complete fixture" and list(
        tmp_path.iterdir()
    ) == [path]
    monkeypatch.setattr(io, "open_source", lambda *args: LocalResponse(b"next", 4))
    assert (
        io.download_source("fixture", path, agent="unit", timeout=1)
        == sha256(b"next").hexdigest()
    )
    assert path.read_bytes() == b"next" and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "first,dest,ok",
    [
        ("huggingface.co", "https://us.aws.cdn.hf.co/fixture?signature=test", True),
        ("huggingface.co", "https://cas-bridge.xethub.hf.co/fixture", True),
        (
            "raw.githubusercontent.com",
            "https://raw.githubusercontent.com/another",
            True,
        ),
        ("api.osv.dev", "https://api.osv.dev/another", True),
        ("huggingface.co", "https://files.example.test/fixture", False),
        ("api.osv.dev", "https://us.aws.cdn.hf.co/fixture", False),
        ("huggingface.co", "http://us.aws.cdn.hf.co/fixture", False),
        ("huggingface.co", "https://user@us.aws.cdn.hf.co/fixture", False),
        ("huggingface.co", "https://us.aws.cdn.hf.co:8443/fixture", False),
        ("huggingface.co", "https://us.aws.cdn.hf.co.example.test/fixture", False),
        ("huggingface.co", "https://us.aws.cdn.hf.co/fixture#", False),
        ("huggingface.co", "file:///tmp/example", False),
    ],
)
def test_source_policy_checked_on_real_redirect_handler_without_network(
    first, dest, ok
):
    from urllib.request import Request

    handler = io._HttpsRedirect(first)
    original = Request(f"https://{first}/fixture")
    if not ok:
        with pytest.raises(ValueError):
            handler.redirect_request(original, None, 302, "", {}, dest)
        return
    forwarded = handler.redirect_request(original, None, 302, "", {}, dest)
    assert forwarded.full_url == dest
    with pytest.raises(ValueError):
        handler.redirect_request(
            forwarded, None, 302, "", {}, "https://other.example.test/file"
        )


def test_publisher_cdn_cannot_be_used_as_an_unreviewed_initial_source():
    with pytest.raises(ValueError):
        io.open_source("https://us.aws.cdn.hf.co/test", "fixture", 1)


@pytest.mark.parametrize(
    "data",
    [
        b"<testsuite>",
        b"<!DOCTYPE testsuite><testsuite/>",
        b"\xff",
        b"<suite>" * 40 + b"</suite>" * 40,
        b"",
    ],
)
def test_ci_index_refuses_unsupported_or_incomplete_reports(tmp_path, data):
    p = tmp_path / "report.xml"
    p.write_bytes(data)
    with pytest.raises(ValueError):
        ci.read_junit(p)


def test_ci_index_checks_size_before_parsing(tmp_path, monkeypatch):
    monkeypatch.setattr(ci, "MAX_JUNIT_BYTES", 12)
    p = tmp_path / "report.xml"
    p.write_bytes(b"<testsuites/>")
    with pytest.raises(ValueError, match="limit"):
        ci.read_junit(p)


def test_ci_index_cli_emits_hash_of_actual_valid_bytes(tmp_path):
    sha = "a" * 40
    payload = (
        f'<?xml version="1.0" encoding="utf-8"?><testsuite tests="1" errors="0" failures="0" '
        f'skipped="0" name="{sha}"><testcase classname="tests.test_example" name="test_ok"/></testsuite>'
    ).encode()
    for name in ci.SUITES:
        (tmp_path / name).write_bytes(payload)
    target = tmp_path / "index.json"
    proc = subprocess.run(
        [
            sys.executable,
            "scripts/index_ci_evidence.py",
            "--source-commit",
            sha,
            "--reports",
            str(tmp_path),
            "--output",
            str(target),
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(target.read_text())
    assert len(result["suites"]) == len(ci.SUITES)
    assert {s["sha256"] for s in result["suites"]} == {sha256(payload).hexdigest()}
