"""Local legal-hold custody controls using a recording SQL seam only.

No PostgreSQL connection, deletion, archive write or actual retention operation
occurs. The real planner is executed against immutable fixture rows, with its
intended SQL arguments recorded for assertion.
"""
import hashlib
from datetime import UTC, datetime, timedelta
from itertools import permutations

import pytest

from backend.security_ingest import SecurityEventV2, canonical, enforce_retention

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
OLD = NOW - timedelta(days=120)
TENANT = "retention-lab"
SOURCE = "source-lab"
HELD = "held-asset"
FREE = "free-asset"


class Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class RecordingConnection:
    """Record plans only; do not issue database operations."""

    def __init__(self, holds, rows):
        self.holds = list(holds)
        self.rows = list(rows)
        self.reads = []
        self.archive_plans = []
        self.delete_plans = []
        self.batch_cleanup_plans = []

    def transaction(self, **_):
        return Transaction()

    async def fetch(self, sql, *args):
        self.reads.append((sql,args))
        assert args[0] == TENANT
        if "FROM titan_ingest.legal_hold" in sql:
            return self.holds
        if "FROM titan_ingest.event" in sql:
            return self.rows
        raise AssertionError("unexpected SQL read")

    async def execute(self, sql, *args):
        if "INSERT INTO titan_ingest.archive_receipt" in sql:
            self.archive_plans.append(args)
        elif "DELETE FROM titan_ingest.batch" in sql:
            self.batch_cleanup_plans.append(args)
        else:
            raise AssertionError("unexpected planned SQL")

    async def executemany(self, sql, args):
        assert "DELETE FROM titan_ingest.event" in sql
        self.delete_plans.extend(list(args))


def hold(asset=HELD, *, source=SOURCE, since=None, until=None):
    return {"hold_id":"h1","source":source,"asset":asset,"since":since,"until":until}


def raw_row(i, payload, *, source=SOURCE, observed=OLD):
    return {
        "source":source,"event_id":i,"observed":observed,"received":OLD,
        "payload":payload,"digest":b"local-fixture-digest",
    }


def real_row(i, asset, *, source=SOURCE, observed=OLD):
    event=SecurityEventV2(version=2,tenant=TENANT,source=source,event_id=i,asset=asset,
                          kind="metric",action="degradation",outcome="failure",observed=observed)
    return raw_row(i,canonical(event),source=source,observed=observed)


async def plan(holds, rows):
    conn=RecordingConnection(holds,rows)
    result=await enforce_retention(conn,TENANT,now=NOW,retention_days=90,archive_id="fixture-archive")
    return conn,result


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    b"{",
    b"\xff",
    b"{}",
    b'{"asset":null}',
    b'{"asset":42}',
    b'{"asset":""}',
    b'{"asset":"invalid/name"}',
    b"[]",
    b"null",
    b'{"asset":"held-asset","asset":"free-asset"}',
    b'{"asset":"free-asset","asset":"held-asset"}',
])
async def test_undecidable_asset_cannot_exclude_plausible_hold(payload):
    unknown=raw_row("unknown",payload)
    conn,report=await plan([hold()],[unknown])
    assert report["expired_examined"]==1
    assert report["purged"]==0 and report["held_skipped"]==1
    assert report["unresolved_asset_hold_skipped"]==1
    assert report["archive_id"] is None and report["archive_sha256"] is None
    assert not conn.archive_plans and not conn.delete_plans and not conn.batch_cleanup_plans


@pytest.mark.asyncio
async def test_ambiguous_candidate_retained_while_known_eligible_event_plan_unchanged():
    unknown=raw_row("uncertain",b"{")
    known_held=real_row("held",HELD)
    known_free=real_row("free",FREE)
    conn,report=await plan([hold()],[unknown,known_held,known_free])
    assert report["held_skipped"]==2 and report["unresolved_asset_hold_skipped"]==1
    assert report["purged"]==1 and report["expired_examined"]==3
    assert conn.delete_plans==[(TENANT,SOURCE,"free")]
    assert report["payload_bytes_archived"]==len(known_free["payload"])
    expected=hashlib.sha256(hashlib.sha256(known_free["payload"]).digest()).hexdigest()
    assert report["archive_sha256"]==expected
    receipt,=conn.archive_plans
    assert receipt[4]==1 and receipt[5]==len(known_free["payload"]) and receipt[6]==2
    assert receipt[7].hex()==expected


@pytest.mark.asyncio
@pytest.mark.parametrize("possible_hold", [
    hold(source="unrelated"),
    hold(since=OLD+timedelta(seconds=1)),
    hold(until=OLD),
])
async def test_other_source_or_nonoverlapping_time_hold_does_not_block_eligible_plan(possible_hold):
    row=raw_row("unrelated",b"{")
    conn,report=await plan([possible_hold],[row])
    assert report["held_skipped"]==0 and report["purged"]==1
    assert conn.delete_plans==[(TENANT,SOURCE,"unrelated")]


@pytest.mark.asyncio
async def test_definite_source_hold_takes_precedence_and_is_not_uncertain(monkeypatch):
    row=raw_row("malformed",b"{")
    hints=[hold(),hold(asset=None),hold(source="other")]
    for order in permutations(hints):
        conn,report=await plan(order,[row])
        assert report["held_skipped"]==1 and report["purged"]==0
        assert report["unresolved_asset_hold_skipped"]==0
        assert not conn.archive_plans and not conn.delete_plans


@pytest.mark.asyncio
async def test_no_holds_retains_existing_expiry_decision_for_unknown_payload():
    row=raw_row("unrelated",b"{")
    conn,report=await plan([], [row])
    assert report["purged"]==1 and report["held_skipped"]==0
    assert conn.delete_plans==[(TENANT,SOURCE,"unrelated")]


@pytest.mark.asyncio
async def test_known_canonical_asset_and_time_boundaries_are_preserved():
    before=real_row("before",HELD,observed=OLD-timedelta(seconds=1))
    exact_since=real_row("included",HELD,observed=OLD)
    exact_until=real_row("excluded",HELD,observed=OLD+timedelta(seconds=1))
    free=real_row("free",FREE,observed=OLD)
    conn,report=await plan([hold(since=OLD,until=OLD+timedelta(seconds=1))],
                           [before,exact_since,exact_until,free])
    assert report["held_skipped"]==1 and report["purged"]==3
    assert conn.delete_plans==[(TENANT,SOURCE,"before"),(TENANT,SOURCE,"excluded"),(TENANT,SOURCE,"free")]
