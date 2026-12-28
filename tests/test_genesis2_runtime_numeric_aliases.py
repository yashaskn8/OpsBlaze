"""Compact receipt aliases may assert one equivalent typed observation, never two conflicting ones."""
import pytest

from backend.investigator import runtime_causal as runtime
from tests.test_genesis2_runtime_receipt_scope import REV, _receipt


@pytest.mark.parametrize("source,payload", [
    ("ops.resources", {"sat": False, "qd": 12, "qdepth": 80}),
    ("ops.resources", {"sat": False, "qw": 300, "qwait_ms": 2500}),
    ("ops.resources", {"sat": False, "qd": 1, "qdepth": True}),
    ("ops.resources", {"sat": False, "qd": 49, "qdepth": 49.0}),
    ("ops.resources", {"sat": False, "cpu": .1, "qd": None, "qdepth": 50}),
    ("ops.resources", {"sat": False, "qd": 20, "qdepth": None}),
    ("ops.resources", {"sat": False, "qw": 0, "qwait_ms": False}),
    ("ops.resources", {"sat": False, "qw": .1, "qwait_ms": "0.1"}),
    ("ops.resources", {"sat": True, "qw": 2**53 + 1, "qwait_ms": float(2**53)}),
    ("ops.postgres", {"ok": True, "lw": 0, "ug": 0, "mw": .1, "cu": .1, "lock_wait": 1}),
    ("ops.postgres", {"ok": True, "lw": 0, "ug": 0, "mw": .1, "cu": .1, "ungranted": 2}),
    ("ops.postgres", {"ok": True, "lw": 0, "ug": 0, "mw": .1, "cu": .1, "max_wait_s": 300}),
    ("ops.postgres", {"ok": True, "lw": 0, "ug": 0, "mw": .1, "cu": .1, "util": .9}),
    ("ops.postgres", {"ok": True, "lw": 0, "ug": 0, "mw": .1, "cu": .1, "lock_wait": False}),
    ("ops.postgres", {"ok": True, "lw": 0, "ug": 0, "mw": .1, "cu": .1, "ungranted": 0.0}),
    ("ops.postgres", {"ok": True, "lw": None, "ug": 0, "mw": .1, "cu": .1, "lock_wait": 1}),
    ("ops.postgres", {"ok": True, "lw": 0, "ug": 0, "mw": .1, "cu": .1, "max_wait_s": None}),
])
def test_contradictory_numeric_alias_rejects_atomic_receipt_not_independent_evidence(source, payload):
    bad = _receipt(source, {"service": "api", **payload})
    good = _receipt("ops.health", {"services": {"api": {"s": "D", "c": 503}}})
    records, rejected = runtime._evidence_rows_to_records([bad, good], expected_revision=REV)
    assert rejected == [str(bad.id)]
    assert [r.evidence_id for r in records] == [str(good.id)]


@pytest.mark.parametrize("payload", [
    {"qd": 49, "qw": 100},
    {"qdepth": 49, "qwait_ms": 100.0},
    {"qd": 49, "qdepth": 49, "qw": 100, "qwait_ms": 100.0},
])
def test_resource_canonical_legacy_and_matching_aliases_yield_same_observation(payload):
    row = _receipt("ops.resources", {"service": "api", "sat": False, **payload})
    records, rejected = runtime._evidence_rows_to_records([row], expected_revision=REV)
    assert not rejected and len(records) == 1
    assert records[0].availability == "OBSERVED"
    assert records[0].payload["queue_depth"] == 49
    assert type(records[0].payload["queue_depth"]) is int
    assert records[0].payload["queue_wait_ms"] == 100.0
    assert records[0].payload["saturated"] is False


@pytest.mark.parametrize("payload", [
    {"lw": 1, "ug": 0, "mw": 2, "cu": .4},
    {"lock_wait": 1, "ungranted": 0, "max_wait_s": 2.0, "util": .4},
    {"lw": 1, "lock_wait": 1, "ug": 0, "ungranted": 0,
     "mw": 2, "max_wait_s": 2.0, "cu": .4, "util": .4},
])
def test_postgres_canonical_legacy_and_matching_aliases_preserve_contention(payload):
    row = _receipt("ops.postgres", {"service": "pg", "ok": False, **payload})
    records, rejected = runtime._evidence_rows_to_records([row], expected_revision=REV)
    assert not rejected and len(records) == 1
    assert records[0].availability == "OBSERVED"
    assert records[0].payload["lock_waiting_queries"] == 1
    assert records[0].payload["ungranted_locks"] == 0
    assert records[0].payload["max_lock_wait_seconds"] == 2.0
    assert records[0].payload["connection_utilization"] == .4
    assert records[0].payload["contended"] is True


def test_null_alias_pair_remains_explicitly_missing_not_zero():
    row = _receipt("ops.resources", {"service": "api", "sat": False, "cpu": .1,
                                    "qd": None, "qdepth": None, "qw": None, "qwait_ms": None})
    records, rejected = runtime._evidence_rows_to_records([row], expected_revision=REV)
    assert not rejected and len(records) == 1 and records[0].availability == "OBSERVED"
    assert records[0].payload["queue_depth"] is None
    assert records[0].payload["queue_wait_ms"] is None


def test_null_only_pairs_do_not_create_evidence():
    resource = _receipt("ops.resources", {"service": "api", "sat": False, "qd": None, "qdepth": None})
    pg = _receipt("ops.postgres", {"service": "pg", "ok": False, "lw": None, "lock_wait": None,
                                   "ug": 0, "mw": 0.0, "cu": .1})
    records, rejected = runtime._evidence_rows_to_records([resource, pg], expected_revision=REV)
    assert not rejected and len(records) == 2
    assert all(r.availability == "UNAVAILABLE" for r in records)
