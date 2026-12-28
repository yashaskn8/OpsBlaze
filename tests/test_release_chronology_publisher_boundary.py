"""Public publisher provenance and pre-contact URL policy; no network requests."""
import subprocess
from pathlib import Path
from urllib.request import Request

import pytest

from scripts import historical_evidence_io as source
from scripts import prepare_release_chronology as chronology


def _repo(tmp_path: Path, payload: str):
    repo = tmp_path / "public"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),*args], timeout=15).decode().strip()
    git("init","-q")
    name = repo/"advisories/github-reviewed/2025/02/example/advisory.json"
    name.parent.mkdir(parents=True)
    name.write_text(payload, encoding="utf-8")
    git("add",".")
    git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","public fixture")
    return repo, git("rev-parse","HEAD"), name


def test_chronology_reads_immutable_publisher_blobs_not_local_worktree(tmp_path):
    repo, revision, name = _repo(tmp_path, '{"affected":[{"package":{"ecosystem":"PyPI","name":"Public_Lib"}}]}')
    name.write_text('{"affected":[{"package":{"ecosystem":"PyPI","name":"private-fixture-only"}}]}')
    assert chronology.public_package_names(repo, revision, ("02",), 1) == {"public-lib"}
    with pytest.raises(ValueError, match="cohort"):
        chronology.public_package_names(repo, revision, ("02",), 2)


def test_chronology_rejects_a_non_blob_advisory_entry(tmp_path):
    repo, _revision, name = _repo(tmp_path, '{"affected":[]}')
    name.unlink()
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),*args], timeout=15).decode().strip()
    # The publisher reads the Git tree. Write an actual mode 120000 entry
    # even on Windows hosts where creating a worktree symlink is prohibited.
    target = subprocess.check_output(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input=b"missing-local-target", timeout=15,
    ).decode().strip()
    path = name.relative_to(repo).as_posix()
    git("update-index", "--add", "--cacheinfo", f"120000,{target},{path}")
    git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","link fixture")
    assert git("ls-tree", "HEAD", "--", path).startswith(f"120000 blob {target}")
    with pytest.raises(ValueError, match="blob"):
        chronology.public_package_names(repo, git("rev-parse","HEAD"), ("02",), 1)


@pytest.mark.parametrize("url", [
    "http://pypi.org/pypi/name/json",
    "https://unrelated.example/pypi/name/json",
    "https://pypi.org:444/pypi/name/json",
    "https://user@pypi.org/pypi/name/json",
])
def test_chronology_publisher_policy_rejects_redirect_before_contact(url):
    assert "pypi.org" in source.PUBLIC_SOURCES
    req = Request("https://pypi.org/pypi/name/json")
    with pytest.raises(ValueError):
        source._HttpsRedirect("pypi.org").redirect_request(req, None, 302, "Found", {}, url)


def test_actual_chronology_never_requests_a_mutated_worktree_name_or_untrusted_redirect(tmp_path, monkeypatch):
    import io
    import urllib.request
    from email.message import Message
    from urllib.response import addinfourl

    repo, _revision, filename = _repo(tmp_path, '{"affected":[]}')
    payload = '{"affected":[{"package":{"ecosystem":"PyPI","name":"public-lib"}}]}'
    filename.write_text(payload)
    for i in range(799):
        (filename.parent / f"case-{i}.json").write_text(payload)
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),*args], timeout=20).decode().strip()
    git("add",".")
    git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","public cohort fixture")
    monkeypatch.setattr(chronology, "REV", git("rev-parse","HEAD"))
    filename.write_text('{"affected":[{"package":{"ecosystem":"PyPI","name":"private-fixture-only"}}]}')
    contacts = []

    class LocalSyntheticHTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):
            contacts.append(req.full_url)
            headers = Message()
            if req.full_url.startswith("https://pypi.org/"):
                headers["Location"] = "https://unrelated.example/metadata"
                response = addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
                response.msg = "Found"
                return response
            payload = b'{"releases":{}}'
            headers["Content-Length"] = str(len(payload))
            response = addinfourl(io.BytesIO(payload), headers, req.full_url, 200)
            response.msg = "OK"
            return response

    original_build = urllib.request.build_opener
    def fixture_opener(*handlers):
        return original_build(LocalSyntheticHTTPS(), *handlers)

    # No actual request can leave this fixture. Check both the incumbent
    # global opener and the explicit publisher opener used after correction.
    monkeypatch.setattr(urllib.request, "_opener", fixture_opener())
    monkeypatch.setattr(source, "build_opener", fixture_opener)
    monkeypatch.setattr(chronology.time, "sleep", lambda _delay: None)
    chronology.run(repo, tmp_path/"out")
    assert contacts and set(contacts) == {"https://pypi.org/pypi/public-lib/json"}



def test_chronology_remains_directly_executable_without_pythonpath(monkeypatch):
    import os
    import sys

    root = Path(chronology.__file__).resolve().parents[1]
    monkeypatch.delenv("PYTHONPATH", raising=False)
    completed = subprocess.run(
        [sys.executable, str(root/"scripts/prepare_release_chronology.py"), "--help"],
        cwd=root, env=os.environ.copy(), capture_output=True, timeout=20, check=False,
    )
    assert completed.returncode == 0 and b"usage:" in completed.stdout
