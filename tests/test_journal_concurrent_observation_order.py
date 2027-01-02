from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import sqlite3
from threading import Barrier
import time

from backend.prometheus_alerts import JOURNAL_RETENTION, latest_snapshot, record_snapshot


def _report(base, i):
    return {'schema_version': 1, 'source': 'prometheus_active_alerts', 'observed_at': (base+timedelta(microseconds=i)).isoformat(), 'alerts': []}


def _body(report):
    return json.dumps(report, sort_keys=True, separators=(',', ':'), allow_nan=False)


def test_competing_migration_writes_keep_latest_snapshot_and_exact_retained_rows(tmp_path):
    path = tmp_path / 'legacy.sqlite'
    base = datetime(2027, 1, 2, tzinfo=UTC)
    original = {}
    with sqlite3.connect(path) as db:
        db.execute('''CREATE TABLE alert_snapshots(sequence INTEGER PRIMARY KEY, source_id TEXT NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(source_id,digest))''')
        for i in range(1, JOURNAL_RETENTION+1):
            body = _body(_report(base, i))
            pin = sha256(body.encode()).hexdigest()
            original[pin] = body
            db.execute('INSERT INTO alert_snapshots(source_id,digest,body) VALUES(?,?,?)', ('fixture',pin,body))
        for i in (1,2):
            body = _body({'legacy': i})
            db.execute('INSERT INTO alert_snapshots(source_id,digest,body) VALUES(?,?,?)', ('legacy',sha256(body.encode()).hexdigest(),body))
    path.chmod(0o600)
    barrier = Barrier(5)
    def write(i):
        barrier.wait(timeout=5)
        try:
            return record_snapshot(str(path),'fixture',_report(base,i))
        except ValueError as exc:
            assert i == 0 and 'outside retained chronology' in str(exc)
            return None
    def read():
        barrier.wait(timeout=5)
        seen=[]
        for _ in range(20):
            seen.append(latest_snapshot(str(path),'fixture')['observed_at'])
            time.sleep(.001)
        assert seen == sorted(seen)
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures=[pool.submit(write,i) for i in (JOURNAL_RETENTION+1,JOURNAL_RETENTION+2,0,JOURNAL_RETENTION)]
        reader=pool.submit(read)
        pins=[f.result(timeout=15) for f in futures]
        reader.result(timeout=15)
    assert pins[2] is None and all(pins[i] for i in (0,1,3))
    assert latest_snapshot(str(path),'fixture')==_report(base,JOURNAL_RETENTION+2)
    assert latest_snapshot(str(path),'legacy')=={'legacy':2}
    with sqlite3.connect(path) as db:
        rows=db.execute('SELECT digest,body FROM alert_snapshots WHERE source_id=?',('fixture',)).fetchall()
    assert len(rows)==JOURNAL_RETENTION
    assert all(sha256(body.encode()).hexdigest()==pin for pin,body in rows)
    assert all(body==original[pin] for pin,body in rows if pin in original)
    assert sum(pin in original for pin,_ in rows)==JOURNAL_RETENTION-2


def test_competing_first_writes_and_exact_retry(tmp_path):
    path = str(tmp_path/'fresh.sqlite')
    base = datetime(2027, 1, 2, tzinfo=UTC)
    barrier=Barrier(3)
    def write(i):
        barrier.wait(timeout=5)
        return record_snapshot(path,'fixture',_report(base,i))
    with ThreadPoolExecutor(max_workers=3) as pool:
        pins=[f.result(timeout=10) for f in [pool.submit(write,i) for i in (2,1,2)]]
    assert pins[0]==pins[2] and pins[1]!=pins[0]
    assert latest_snapshot(path,'fixture')==_report(base,2)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM alert_snapshots').fetchone()[0]==2
