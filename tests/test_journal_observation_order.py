"""Ordinary out-of-order local persistence and observation chronology."""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from backend.prometheus_alerts import JOURNAL_RETENTION, latest_snapshot, record_snapshot


def report(stamp, state):
    return {"schema_version":1,"source":"prometheus_active_alerts",
            "observed_at":stamp.isoformat(),"alerts": [state] if state else []}


def test_delayed_save_cannot_replace_newer_observed_state(tmp_path):
    db=str(tmp_path/"journal.sqlite")
    base=datetime(2027,1,2,tzinfo=timezone.utc)
    older=report(base,"firing")
    newer=report(base+timedelta(microseconds=1),"")
    record_snapshot(db,"source",newer)
    old=record_snapshot(db,"source",older)
    assert record_snapshot(db,"source",older)==old
    assert latest_snapshot(db,"source")==newer
    with sqlite3.connect(db) as c:
        rows=c.execute("SELECT digest,body FROM alert_snapshots ORDER BY sequence").fetchall()
    assert len(rows)==2
    assert all(hashlib.sha256(body.encode()).hexdigest()==digest for digest,body in rows)
    assert [json.loads(body) for _,body in rows]==[newer,older]


def test_timezone_equivalent_order_and_legacy_source_preserved(tmp_path):
    db=str(tmp_path/"journal.sqlite")
    base=datetime(2027,1,2,12,tzinfo=timezone.utc)
    later=report(base+timedelta(seconds=1),"")
    # Calendar representation sorts later lexically, but instant is earlier.
    early=report(base.astimezone(timezone(timedelta(hours=5,minutes=30))),"firing")
    record_snapshot(db,"source",later)
    record_snapshot(db,"source",early)
    assert latest_snapshot(db,"source")==later
    record_snapshot(db,"legacy",{"observation":1})
    record_snapshot(db,"legacy",{"observation":2})
    assert latest_snapshot(db,"legacy")=={"observation":2}


def test_read_legacy_table_before_migration_preserves_raw_rows(tmp_path):
    db=tmp_path/"legacy.sqlite"
    base=datetime(2027,1,2,tzinfo=timezone.utc)
    old,new=report(base,"firing"),report(base+timedelta(seconds=1),"")
    with sqlite3.connect(db) as c:
        c.execute("""CREATE TABLE alert_snapshots(sequence INTEGER PRIMARY KEY, source_id TEXT NOT NULL,
                    digest TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(source_id,digest))""")
        for row in (new,old):
            b=json.dumps(row,sort_keys=True,separators=(",",":"),allow_nan=False)
            c.execute("INSERT INTO alert_snapshots(source_id,digest,body) VALUES (?,?,?)",
                      ("source",hashlib.sha256(b.encode()).hexdigest(),b))
        original=c.execute("SELECT sequence,digest,body FROM alert_snapshots").fetchall()
    db.chmod(0o600)
    assert latest_snapshot(str(db),"source")==new
    with sqlite3.connect(db) as c:
        assert not any(x[1]=="observation_utc" for x in c.execute("PRAGMA table_info(alert_snapshots)"))
    record_snapshot(str(db),"source",new)  # additive index migration + exact retry
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT sequence,digest,body FROM alert_snapshots").fetchall()==original
    assert latest_snapshot(str(db),"source")==new


def test_retention_prefers_observed_chronology_and_rejects_evicted_write(tmp_path):
    db=str(tmp_path/"bounded.sqlite")
    base=datetime(2027,1,2,tzinfo=timezone.utc)
    newest=report(base+timedelta(seconds=JOURNAL_RETENTION),"")
    record_snapshot(db,"source",newest)
    # Old arrivals land behind the newest observation in insertion order.
    for i in range(JOURNAL_RETENTION - 1,0,-1):
        record_snapshot(db,"source",report(base+timedelta(seconds=i),"firing"))
    with pytest.raises(ValueError,match="outside retained chronology"):
        record_snapshot(db,"source",report(base,"firing"))
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM alert_snapshots WHERE source_id='source'").fetchone()[0]==JOURNAL_RETENTION
    assert latest_snapshot(db,"source")==newest


def test_invalid_supplied_timestamp_refuses_to_create_journal(tmp_path):
    db=tmp_path/"invalid.sqlite"
    with pytest.raises(ValueError,match="observation timestamp"):
        record_snapshot(str(db),"source",{"observed_at":"2027-01-02T00:00:00","alerts":[]})
    assert not db.exists()
