"""Local durable trace contract controls, not a production ingestor or score."""
from dataclasses import replace
from datetime import timedelta
import sqlite3

import pytest

from backend.investigator.local_trace_journal import LocalTraceJournal
from test_local_timing_receipt import NOW, captured_and_bound


def _rows(path):
    with sqlite3.connect(path) as con:
        return con.execute(
            """SELECT evidence_id, record_bytes, record_sha256, binding_bytes, binding_sha256,
                      admission_bytes, admission_sha256
               FROM local_trace_observations ORDER BY evidence_id"""
        ).fetchall()


def test_exact_append_retry_reopen_and_historical_read(tmp_path):
    original, binding = captured_and_bound()
    path = tmp_path / "local.sqlite"
    journal = LocalTraceJournal(path)
    added = journal.append(original, binding=binding, now=NOW)
    before = _rows(path)
    retried = LocalTraceJournal(path).append(original, binding=binding, now=NOW + timedelta(seconds=5))
    assert added["status"] == "INSERTED"
    assert retried == {**added, "status": "ALREADY_PRESENT"}
    assert added["source_authenticity"] == "NOT_ESTABLISHED_BY_LOCAL_JOURNAL"
    assert _rows(path) == before
    assert added["historical_admission"]["admission_evaluated_at"] == NOW.isoformat()
    assert added["historical_admission"]["admission_state"] == "FRESH"
    receipt = LocalTraceJournal(path).read_receipt(original.evidence_id, binding=binding)
    assert receipt == {k:v for k,v in added.items() if k != "status"}
    read = LocalTraceJournal(path).read(original.evidence_id, binding=binding)
    assert read == original
    read.payload["spans"][0]["budget_ms"] = 1
    assert LocalTraceJournal(path).read(original.evidence_id, binding=binding) == original
    fresh = journal.replay(original.evidence_id, binding=binding, now=NOW)
    assert fresh["status"] == "COMPLETE_CAPTURE" and fresh["timing_events"]
    assert fresh["observation"]["payload"] == original.payload
    assert fresh["source_authenticity"] == "NOT_ESTABLISHED_BY_LOCAL_JOURNAL"
    assert fresh["causal_certificate"] is None and not fresh["delivery_authorized"] and not fresh["auto_execute"]
    stale = journal.replay(original.evidence_id, binding=binding, now=NOW + timedelta(seconds=301))
    assert stale["status"] == "ABSTAIN" and not stale["timing_events"]
    assert stale["historical_admission"] == added["historical_admission"]
    assert _rows(path) == before


def test_conflicting_identity_and_independent_read_binding(tmp_path):
    original, binding = captured_and_bound()
    path = tmp_path / "local.sqlite"
    journal = LocalTraceJournal(path)
    journal.append(original, binding=binding, now=NOW)
    before = _rows(path)
    changed = replace(original, target_version="new-version")
    changed_pin = replace(binding, target_version="new-version")
    with pytest.raises(ValueError):
        journal.append(changed, binding=changed_pin, now=NOW)
    with pytest.raises(ValueError):
        journal.read(original.evidence_id, binding=replace(binding, common_clock_id="other-clock"))
    with pytest.raises(ValueError):
        journal.read("other-id", binding=binding)
    with pytest.raises(KeyError):
        journal.read("other-id", binding=replace(binding, evidence_id="other-id"))
    assert _rows(path) == before


def test_capacity_is_checked_transactionally_without_eviction(tmp_path):
    original, binding = captured_and_bound()
    probe = LocalTraceJournal(tmp_path / "probe.sqlite")
    sizes = probe.append(original, binding=binding, now=NOW)
    fit = sizes["record_bytes"] + sizes["binding_bytes"] + sizes["admission_bytes"]
    path = tmp_path / "bounded.sqlite"
    journal = LocalTraceJournal(path, max_records=1, max_total_bytes=fit)
    assert journal.append(original, binding=binding, now=NOW)["status"] == "INSERTED"
    before = _rows(path)
    extra = replace(original, evidence_id="separate-evidence")
    extra_pin = replace(binding, evidence_id=extra.evidence_id)
    with pytest.raises(ValueError, match="capacity"):
        journal.append(extra, binding=extra_pin, now=NOW)
    assert journal.append(original, binding=binding, now=NOW)["status"] == "ALREADY_PRESENT"
    assert _rows(path) == before
    too_small = tmp_path / "small.sqlite"
    with pytest.raises(ValueError, match="capacity"):
        LocalTraceJournal(too_small, max_total_bytes=fit - 1).append(original, binding=binding, now=NOW)
    assert _rows(too_small) == []


def test_failed_insert_rolls_back_and_can_retry(tmp_path):
    original, binding = captured_and_bound()
    path = tmp_path / "local.sqlite"
    journal = LocalTraceJournal(path)
    with sqlite3.connect(path) as con:
        con.execute("""CREATE TRIGGER test_failed_insert BEFORE INSERT ON local_trace_observations
                    BEGIN SELECT RAISE(ABORT,'test local write interruption'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        journal.append(original, binding=binding, now=NOW)
    assert _rows(path) == []
    with sqlite3.connect(path) as con:
        con.execute("DROP TRIGGER test_failed_insert")
    assert journal.append(original, binding=binding, now=NOW)["status"] == "INSERTED"
    assert journal.read(original.evidence_id, binding=binding) == original


def test_corrupted_local_record_is_not_an_admitted_observation(tmp_path):
    original, binding = captured_and_bound()
    path = tmp_path / "local.sqlite"
    journal = LocalTraceJournal(path)
    journal.append(original, binding=binding, now=NOW)
    with sqlite3.connect(path) as con:
        con.execute("UPDATE local_trace_observations SET record_bytes = ? WHERE evidence_id = ?",
                    (b"damaged normalized record", original.evidence_id))
    with pytest.raises(ValueError, match="integrity"):
        journal.read(original.evidence_id, binding=binding)
    with pytest.raises(ValueError, match="integrity"):
        journal.replay(original.evidence_id, binding=binding, now=NOW)


def test_refuses_existing_unrelated_sqlite_without_mutation(tmp_path):
    path = tmp_path / "not-a-journal.sqlite"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE unrelated (value TEXT)")
        con.execute("INSERT INTO unrelated VALUES ('preserved')")
    path.chmod(0o600)
    with pytest.raises(ValueError, match="unrelated"):
        LocalTraceJournal(path)
    with sqlite3.connect(path) as con:
        assert con.execute("SELECT * FROM unrelated").fetchall() == [("preserved",)]
        assert con.execute("PRAGMA application_id").fetchone()[0] == 0
