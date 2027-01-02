"""Bounded atomic local acquisition batch controls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import sqlite3
import pytest
from backend.investigator.local_trace_journal import LocalTraceJournal, MAX_LOCAL_TRACE_BATCH_RECORDS
from test_local_timing_receipt import NOW, captured_and_bound
from test_local_trace_journal import _rows


def _batch():
    record, binding = captured_and_bound()
    return [(replace(record, evidence_id=f"local-batch-{i}"),
             replace(binding, evidence_id=f"local-batch-{i}")) for i in range(3)]


def test_batch_matches_single_order_and_historical_retries(tmp_path):
    rows = _batch()
    single_path, batch_path = tmp_path / "single.sqlite", tmp_path / "batch.sqlite"
    single, batch = LocalTraceJournal(single_path), LocalTraceJournal(batch_path)
    expected = [single.append(record, binding=binding, now=NOW) for record, binding in rows]
    assert batch.append_many(rows, now=NOW) == expected
    assert _rows(batch_path) == _rows(single_path)
    assert batch.append_many(rows, now=NOW + timedelta(seconds=5)) == [
        {**item, "status": "ALREADY_PRESENT"} for item in expected]
    assert _rows(batch_path) == _rows(single_path)
    for record, binding in rows:
        assert LocalTraceJournal(batch_path).read(record.evidence_id, binding=binding) == record


def test_batch_conflict_and_invalid_binding_leave_no_partial_commit(tmp_path):
    rows = _batch()
    r, b = rows[0]
    conflict = (replace(r, target_version="changed"), replace(b, target_version="changed"))
    path = tmp_path / "batch.sqlite"
    journal = LocalTraceJournal(path)
    with pytest.raises(ValueError):
        journal.append_many([*rows[:2], conflict], now=NOW)
    assert _rows(path) == []
    with pytest.raises(ValueError):
        journal.append_many([*rows[:2], (rows[2][0], replace(rows[2][1], source_id="different"))], now=NOW)
    assert _rows(path) == []
    assert all(r["status"] == "INSERTED" for r in journal.append_many(rows, now=NOW))


def test_batch_capacity_and_repeated_identity(tmp_path):
    rows = _batch()
    path = tmp_path / "limited.sqlite"
    journal = LocalTraceJournal(path, max_records=2)
    with pytest.raises(ValueError, match="capacity"):
        journal.append_many(rows, now=NOW)
    assert _rows(path) == []
    assert [r["status"] for r in journal.append_many([rows[0], rows[0], rows[1]], now=NOW)] == [
        "INSERTED", "ALREADY_PRESENT", "INSERTED"]
    before = _rows(path)
    with pytest.raises(ValueError, match="capacity"):
        journal.append_many([rows[0], rows[2]], now=NOW)
    assert _rows(path) == before
    with pytest.raises(ValueError):
        journal.append_many([], now=NOW)
    with pytest.raises(ValueError):
        journal.append_many([rows[0]] * (MAX_LOCAL_TRACE_BATCH_RECORDS + 1), now=NOW)
    assert _rows(path) == before


def test_batch_late_sqlite_failure_rolls_back_previous_rows(tmp_path):
    rows = _batch(); path = tmp_path / "batch.sqlite"; journal = LocalTraceJournal(path)
    with sqlite3.connect(path) as con:
        con.execute("""CREATE TRIGGER local_disclosed_failure BEFORE INSERT ON local_trace_observations
                    WHEN NEW.evidence_id='local-batch-2'
                    BEGIN SELECT RAISE(ABORT,'local interruption'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        journal.append_many(rows, now=NOW)
    assert _rows(path) == []
    with sqlite3.connect(path) as con:
        con.execute("DROP TRIGGER local_disclosed_failure")
    assert len(journal.append_many(rows, now=NOW)) == 3


def test_concurrent_exact_batches_commit_once(tmp_path):
    path = tmp_path / "batch.sqlite"; rows = _batch()
    a, b = LocalTraceJournal(path), LocalTraceJournal(path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(journal.append_many, rows, now=NOW) for journal in (a, b)]
        states = sorted(tuple(r["status"] for r in future.result()) for future in futures)
    assert states == [("ALREADY_PRESENT",) * 3, ("INSERTED",) * 3]
    assert len(_rows(path)) == 3

