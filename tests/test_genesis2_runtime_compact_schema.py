"""Atomic compact receipt admission with actual malformed local payload controls."""
import hashlib

import pytest

from backend.investigator import runtime_causal as runtime
from tests.test_genesis2_runtime_receipt_scope import REV, _receipt


def _redigest(row, raw):
    row.redacted_excerpt = raw
    row.sha256 = hashlib.sha256(raw.encode()).hexdigest()
    return row


@pytest.mark.parametrize("bad_raw", [
    '"s":"D","s":"H"',              # conflicting identity of the same compact field
    '"s":"H","l":true',             # bool is not a measured duration
    '"s":"H","l":1e999',            # finite source lexeme cannot overflow to infinity
    '"s":"H","l":-1',               # latency cannot be negative
    '"s":"H","c":503',              # explicit healthy state contradicts measured HTTP
    '"s":"D","c":true',             # boolean is not an HTTP status
    '"s":"X","c":200',              # unreachable is not a completed HTTP response
    '"s":"H","db":{"v":"unhealthy"}',  # cannot reinterpret structured value as observed status
])
def test_malformed_health_receipt_is_atomic_and_does_not_erase_other_rows(bad_raw):
    bad = _receipt("ops.health", {"services":{"api":{"s":"H"},"other":{"s":"D"}}})
    # Preserve the exact digested metadata and a separate valid service in the
    # same malformed receipt. The entire receipt is indivisible on admission.
    raw = bad.redacted_excerpt.replace('"api":{"s":"H"}', '"api":{'+bad_raw+'}')
    bad = _redigest(bad, raw)
    good = _receipt("ops.health", {"services":{"api":{"s":"H","c":200}}})
    observed, rejected = runtime._evidence_rows_to_records([bad, good], expected_revision=REV)
    assert rejected == [str(bad.id)]
    assert [r.evidence_id for r in observed] == [str(good.id)]


@pytest.mark.parametrize("body", [
    {"service":"api","process_running":"true","schema_present":None,"database_engine":"sqlite"},
    {"service":"api","process_running":True,"schema_present":42,"database_engine":"sqlite"},
    {"service":"api","process_running":None,"schema_present":None,"database_engine":"sqlite"},
])
def test_runtime_compact_never_promotes_nonboolean_or_absent_witnesses(body):
    bad = _receipt("ops.runtime", body)
    good = _receipt("ops.health", {"services":{"api":{"s":"D","c":503}}})
    observed, rejected = runtime._evidence_rows_to_records([bad, good], expected_revision=REV)
    # Missing both witnesses is explicit unavailable, malformed supplied values are corrupted.
    valid = [r for r in observed if r.availability == "OBSERVED"]
    assert [r.evidence_id for r in valid] == [str(good.id)]
    if body["process_running"] is None and body["schema_present"] is None:
        assert not rejected
        assert [r.availability for r in observed] == ["UNAVAILABLE", "OBSERVED"]
    else:
        assert rejected == [str(bad.id)]


def test_malformed_valid_dependency_payload_cannot_silently_disappear():
    bad = _receipt("ops.dependencies", {"edges": [["api","db"],["broken"]]})
    good = _receipt("ops.health", {"services":{"api":{"s":"D","c":503}}})
    observed, rejected = runtime._evidence_rows_to_records([bad, good], expected_revision=REV)
    assert rejected == [str(bad.id)]
    assert [r.evidence_id for r in observed] == [str(good.id)]


@pytest.mark.parametrize("info", [
    {"s": "UNKNOWN_WORD", "ok": True, "code": 200},
    {"s": "H", "ok": False, "c": 200},
    {"s": "D", "ok": True, "c": 503},
    {"s": "U", "ok": True},
    {"ok": True, "code": 503},
    {"ok": False, "code": True},
    {"s": "H", "c": 200, "code": 503},
])
def test_unsupported_or_conflicting_health_flags_cannot_be_reinterpreted(info):
    bad = _receipt("ops.health", {"services": {"api": info}})
    records, rejected = runtime._evidence_rows_to_records([bad], expected_revision=REV)
    assert not records and rejected == [str(bad.id)]


@pytest.mark.parametrize("payload", [
    {"sat": False, "cpu": 0.91},
    {"sat": False, "qd": 50},
    {"sat": True, "cpu": 0.81, "qd": 12, "qw": 1500.0},
    {"sat": True, "qw": 1999.9998},
])
def test_definite_resource_saturation_contradiction_is_corrupted(payload):
    bad = _receipt("ops.resources", {"service": "api", **payload})
    records, rejected = runtime._evidence_rows_to_records([bad], expected_revision=REV)
    assert rejected == [str(bad.id)] and not records


@pytest.mark.parametrize("lw,ug", [(1, 0), (0, 1)])
def test_postgresql_ok_cannot_deny_an_observed_positive_lock_count(lw, ug):
    row = _receipt("ops.postgres", {
        "service": "pg", "ok": True, "lw": lw, "ug": ug, "mw": 0.1, "cu": 0.1,
    })
    records, rejected = runtime._evidence_rows_to_records([row], expected_revision=REV)
    assert rejected == [str(row.id)] and not records


def test_postgresql_contention_may_be_cluster_wide_despite_no_local_lock_count():
    row = _receipt("ops.postgres", {
        "service": "pg", "ok": False, "lw": 0, "ug": 0, "mw": 0.0, "cu": 0.1,
    })
    records, rejected = runtime._evidence_rows_to_records([row], expected_revision=REV)
    assert not rejected and len(records) == 1
    assert records[0].availability == "OBSERVED"
    assert records[0].payload["contended"] is True


def test_explicit_unknown_and_missing_compact_health_are_not_fabricated_as_healthy():
    row = _receipt("ops.health", {"services": {
        "unknown": {"s": "U", "r": "MALFORMED"},
        "missing": {},
        "legacy": {"ok": True, "code": 200},
    }})
    records, rejected = runtime._evidence_rows_to_records([row], expected_revision=REV)
    assert not rejected
    by_service = {record.target_service: record for record in records}
    assert by_service["unknown"].availability == by_service["missing"].availability == "UNAVAILABLE"
    assert by_service["legacy"].availability == "OBSERVED"
    assert by_service["legacy"].payload["healthy"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value,expected_sat", [
    ("cpu_utilization", 0.84999, False),
    ("cpu_utilization", 0.85001, True),
    ("queue_wait_ms", 1999.99999, False),
    ("queue_wait_ms", 2000.00001, True),
    ("queue_depth", 49.0, False),
    ("queue_depth", 50.0, True),
])
async def test_actual_resource_collector_rounding_does_not_invalidate_its_own_receipt(
    monkeypatch, field, value, expected_sat,
):
    from backend.probes import operational_gateway as gateway
    from backend.probes.operational_targets import OperationalTargetConfig
    from tests.test_genesis2_runtime_receipt_scope import NOW, TARGET, TENANT

    async def local_observation(url, timeout_seconds):
        return {"service": "api", field: value}, None

    monkeypatch.setattr(gateway, "_fetch_object", local_observation)
    cfg = OperationalTargetConfig(
        tenant_id=TENANT, target_id=TARGET, service_archetype="fixture",
        health_endpoints={"api": "http://127.0.0.1:9/health"}, dependencies=(),
        resources_endpoint="http://127.0.0.1:9/resource", services=("api",), revision=REV,
    )
    compact, validity, observed = await gateway._collect_operational_payload(
        None, "ops.resources", cfg, NOW, 2000,
    )
    assert validity == "VALID" and compact["sat"] is expected_sat
    row = _receipt("ops.resources", compact, observed=observed, collected=NOW)
    records, rejected = runtime._evidence_rows_to_records(
        [row], expected_revision=REV, expected_target_config=cfg,
    )
    assert not rejected and len(records) == 1 and records[0].availability == "OBSERVED"
    assert records[0].payload["saturated"] is expected_sat


def test_compact_queue_depth_matches_latest_producer_exact_integer_ceiling():
    bad = _receipt("ops.resources", {"service": "api", "sat": True, "qd": 2**53})
    good = _receipt("ops.resources", {"service": "api", "sat": True, "qd": 2**53 - 1})
    records, rejected = runtime._evidence_rows_to_records([bad, good], expected_revision=REV)
    assert [r.evidence_id for r in records] == [str(good.id)]
    assert rejected == [str(bad.id)]
