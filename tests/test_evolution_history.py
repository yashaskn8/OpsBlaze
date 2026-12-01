from uuid import uuid4
import os
import sqlite3

import pytest

from backend.evaluation.history import load, recent, record


def report():
    return {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False,
            "cross_generation_generalization": "UNVERIFIED", "decision": "KEEP_INCUMBENT"}


def test_persistence_idempotency_and_conflict(tmp_path):
    tmp_path.chmod(0o700)
    path = tmp_path / "history.sqlite"
    identity = str(uuid4())
    digest = record(path, identity, report())
    assert record(path, identity, report()) == digest
    assert recent(path) == [{"run_id": identity, "report_sha256": digest}]
    assert load(path, identity) == report()
    with pytest.raises(ValueError, match="conflicting"):
        record(path, identity, {**report(), "decision": "REVIEW_CANDIDATE"})
    with pytest.raises(ValueError):
        record(path, str(uuid4()), {**report(), "promotion_eligible": True})
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE evolution_review SET body='{}'")
    with pytest.raises(ValueError, match="corrupted"):
        load(path, identity)


def test_rejects_unsafe_journal_path(tmp_path):
    tmp_path.chmod(0o700)
    path = tmp_path / "directory"
    path.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        record(path, str(uuid4()), report())
    if os.name == "posix":
        tmp_path.chmod(0o755)
        with pytest.raises(ValueError, match="owner-only"):
            record(tmp_path / "history.sqlite", str(uuid4()), report())
