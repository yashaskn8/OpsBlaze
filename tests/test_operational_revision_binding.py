"""Stored operational evidence stays scoped to the revision that produced it."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.runtime_causal import _evidence_rows_to_records
from backend.models import Evidence
from backend.probes.operational_gateway import OPS_SOURCE_VERSION, _target_hash

NOW = datetime(2026, 12, 19, 12, tzinfo=UTC)
REV = "5d508cb14f99"


def record(*, rev=REV, source_version=OPS_SOURCE_VERSION, validity="VALID", healthy=True):
    stamp = int(NOW.timestamp() * 1000)
    body = {"kind": "service_health", "services": {"checkout": {
        "s": "H" if healthy else "D", "c": 200 if healthy else 503,
    }}}
    if source_version == OPS_SOURCE_VERSION:
        body["_m"] = {"t": _target_hash("checkout"), "o": stamp, "c": stamp}
        if rev is not None:
            body["_m"]["r"] = rev
    else:
        body["services"]["checkout"] = {"ok": healthy, "code": 200 if healthy else 503}
    excerpt = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return Evidence(
        id=uuid4(), tenant_id="fixture", incident_id=uuid4(), target_id="checkout",
        source="ops.health", source_version=source_version, observed_at=NOW, captured_at=NOW,
        sha256=hashlib.sha256(excerpt.encode()).hexdigest(), redacted_excerpt=excerpt,
        validity=validity, classification="INTERNAL",
    )


@pytest.mark.parametrize("invalid_revision", [None, 17, "abandoned"])
def test_current_format_record_requires_a_valid_revision(invalid_revision):
    row = record(rev=invalid_revision)
    observations, rejected = _evidence_rows_to_records([row], expected_revision=REV)
    assert observations == []
    assert rejected == [str(row.id)]


def test_historical_unversioned_observation_cannot_drive_current_diagnosis():
    historical = record(source_version="ops-collector-v1", healthy=False)
    observations, rejected = _evidence_rows_to_records([historical], expected_revision=REV)
    assert observations == []
    assert rejected == []
    assert analyze_operational_evidence(observations, now=NOW).decision == "ABSTAIN"


def test_matching_current_observation_is_not_overridden_by_unversioned_history():
    historical = record(source_version="ops-collector-v1", healthy=False)
    current = record()
    observations, rejected = _evidence_rows_to_records([historical, current], expected_revision=REV)
    assert rejected == []
    assert [item.evidence_id for item in observations] == [str(current.id)]
    assert analyze_operational_evidence(observations, now=NOW).decision == "NO_FAULT_CONFIRMED"


def test_different_known_revision_is_not_accepted():
    row = record(rev="73dcb57b276c")
    observations, rejected = _evidence_rows_to_records([row], expected_revision=REV)
    assert observations == []
    assert rejected == [str(row.id)]


def test_abandoned_reservation_remains_an_unavailable_receipt():
    row = record(rev="abandoned", validity="INVALID")
    observations, rejected = _evidence_rows_to_records([row], expected_revision=REV)
    assert rejected == []
    assert [item.availability for item in observations] == ["UNAVAILABLE"]
    assert analyze_operational_evidence(observations, now=NOW).decision == "ABSTAIN"


def test_historical_record_is_still_readable_without_claiming_current_scope():
    row = record(source_version="ops-collector-v1")
    observations, rejected = _evidence_rows_to_records([row])
    assert len(observations) == 1
    assert observations[0].evidence_id == str(row.id)
    assert not rejected
