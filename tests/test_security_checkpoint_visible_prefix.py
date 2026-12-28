"""Controlled signed-event query fixtures, not native transaction qualification."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_ingest import (
    DOMAIN_V2,
    SecurityEventV2,
    canonical,
    commit_checkpoint,
    read_events_from_checkpoint,
    read_events_receipt_bounded,
)

END = datetime(2026, 12, 28, 12, tzinfo=UTC)
KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
ENROLLMENT = {"tenant": "tenant", "source": "metrics", "kind": "metric",
              "assets": ["asset"], "public_key": KEY.public_key().public_bytes_raw()}


def row(seq, event_id, observed, received):
    event = SecurityEventV2(
        version=2, tenant="tenant", source="metrics", kind="metric", asset="asset",
        event_id=event_id, observed=observed, action="recovery", outcome="success",
    )
    body = canonical(event)
    return {"seq": seq, "source": "metrics", "event_id": event_id, "observed": observed,
            "received": received, "payload": body, "signature": KEY.sign(DOMAIN_V2 + body)}


def connection(*, rows, checkpoint=None, clock=END):
    conn = MagicMock()
    tx = MagicMock()
    tx.__aenter__ = AsyncMock(return_value=tx)
    tx.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = tx
    conn.fetch = AsyncMock(side_effect=[[ENROLLMENT], rows])
    conn.fetchrow = AsyncMock(return_value=checkpoint)
    conn.fetchval = AsyncMock(return_value=clock)
    return conn


class TestVisibleCheckpointPrefix(IsolatedAsyncioTestCase):
    async def test_deferred_earlier_row_blocks_late_higher_seq(self):
        rows = [
            row(1, "deferred", END + timedelta(seconds=1), END + timedelta(seconds=5)),
            row(2, "late", END - timedelta(seconds=40), END + timedelta(seconds=10)),
        ]
        conn = connection(rows=rows)
        events, cursor = await read_events_from_checkpoint(conn, "tenant", "consumer", until=END)
        self.assertEqual((events, cursor), ([], None))
        query = conn.fetch.await_args_list[1].args[0]
        self.assertIn("observed >= $2", query)
        self.assertNotIn("observed <", query)
        later = connection(rows=rows)
        events, cursor = await read_events_from_checkpoint(
            later, "tenant", "consumer", until=END + timedelta(minutes=1)
        )
        self.assertEqual([event.event_id for event in events], ["deferred", "late"])
        self.assertEqual((cursor["previous_seq"], cursor["last_seq"]), (0, 2))

    async def test_visible_prefix_and_received_lag_lookahead(self):
        rows = [
            row(10, "first", END - timedelta(seconds=30), END - timedelta(seconds=20)),
            row(11, "later-receipt", END - timedelta(seconds=30), END - timedelta(seconds=1)),
            row(12, "out-of-order", END - timedelta(seconds=40), END - timedelta(seconds=15)),
        ]
        cp = {"last_seq": 9}
        conn = connection(rows=rows, checkpoint=cp)
        events, cursor = await read_events_from_checkpoint(
            conn, "tenant", "consumer", until=END, safe_lag_ms=10000
        )
        self.assertEqual([event.event_id for event in events], ["first"])
        self.assertEqual((cursor["previous_seq"], cursor["last_seq"]), (9, 10))
        self.assertTrue(cursor["blocked_by_cutoff"])
        self.assertFalse(cursor["has_more"])
        self.assertNotIn("received <=", conn.fetch.await_args_list[1].args[0])
        later = connection(rows=rows[1:], checkpoint={"last_seq": 10})
        events, cursor = await read_events_from_checkpoint(later, "tenant", "consumer", until=END)
        self.assertEqual([event.event_id for event in events], ["later-receipt", "out-of-order"])
        self.assertEqual(cursor["last_seq"], 12)

    async def test_duplicate_lookahead_fails_before_cursor(self):
        rows = [
            row(1, "a", END - timedelta(seconds=30), END - timedelta(seconds=10)),
            row(1, "b", END - timedelta(seconds=40), END - timedelta(seconds=5)),
        ]
        with self.assertRaisesRegex(ValueError, "duplicate visible"):
            await read_events_from_checkpoint(connection(rows=rows), "tenant", "consumer", until=END, limit=1)

    async def test_opt_in_receipt_bounded_query_and_impossible_clock(self):
        visible = row(1, "valid", END - timedelta(seconds=30), END - timedelta(seconds=1))
        conn = connection(rows=[visible])
        events, quality = await read_events_receipt_bounded(
            conn, "tenant", END - timedelta(hours=1), END, received_before=END
        )
        self.assertEqual(len(events), 1)
        query, *args = conn.fetch.await_args_list[1].args
        self.assertIn("received < $4", query)
        self.assertEqual(args[3], END)
        self.assertFalse(quality["historical_commit_availability_verified"])
        self.assertFalse(quality["receipt_provenance_verified"])
        bad = {**visible, "received": END - timedelta(seconds=40)}
        with self.assertRaisesRegex(ValueError, "receipt chronology"):
            await read_events_receipt_bounded(
                connection(rows=[bad]), "tenant", END - timedelta(hours=1), END, received_before=END
            )

    async def test_generated_cursor_cas_sql_uses_update_only_for_existing(self):
        valid = row(10, "one", END - timedelta(seconds=30), END - timedelta(seconds=10))
        _, cursor = await read_events_from_checkpoint(
            connection(rows=[valid], checkpoint={"last_seq": 9}), "tenant", "consumer", until=END
        )
        result_row = {"last_seq": 10, "last_observed": valid["observed"], "last_source": "metrics",
                      "last_event_id": "one", "events_processed": 3, "watermark": END}
        conn = connection(rows=[], checkpoint=result_row)
        result = await commit_checkpoint(conn, "tenant", "consumer", cursor)
        query, *args = conn.fetchrow.await_args.args
        self.assertIn("UPDATE titan_ingest.checkpoint", query)
        self.assertNotIn("INSERT INTO", query)
        self.assertIn("last_seq = $10::bigint", query)
        self.assertIn("ELSE events_processed END", query)
        self.assertEqual(args[-1], 9)
        self.assertEqual(result["events_processed"], 3)
        with self.assertRaisesRegex(ValueError, "invalid checkpoint"):
            await commit_checkpoint(conn, "tenant", "consumer", {**cursor, "previous_seq": True})
        missing = connection(rows=[], checkpoint=None)
        with self.assertRaisesRegex(ValueError, "non-monotonic"):
            await commit_checkpoint(missing, "tenant", "consumer", cursor)


    async def test_aware_offset_cutoff_normalizes_before_cursor_commit(self):
        valid = row(1, "one", END - timedelta(seconds=30), END - timedelta(seconds=10))
        other_zone = timezone(timedelta(hours=5, minutes=30))
        _, cursor = await read_events_from_checkpoint(
            connection(rows=[valid]), "tenant", "consumer", until=END.astimezone(other_zone)
        )
        self.assertIs(cursor["watermark"].tzinfo, UTC)
        self.assertEqual(cursor["watermark"], END)
        with self.assertRaisesRegex(ValueError, "aware replay cutoff"):
            await read_events_from_checkpoint(connection(rows=[]), "tenant", "consumer", until=END.replace(tzinfo=None))
