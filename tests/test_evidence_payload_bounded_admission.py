"""A digest alone cannot waive size and normal observation-shape constraints."""
from dataclasses import replace
from datetime import UTC, datetime
import hashlib
import json

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import MAX_PAYLOAD_BYTES, build_evidence_record


def record():
    now = datetime.now(UTC)
    return build_evidence_record(source_kind="application_logs", target_service="local",
                                 source_id="log", observed_at=now, ingested_at=now,
                                 payload={"total_lines": 5, "error_count": 5, "error_ratio": 1.0,
                                          "error_categories": {"internal_error": 5}})


def test_externally_recreated_record_cannot_waive_normalized_size_limit():
    base = record()
    oversized = {**base.payload, "extra": "x" * MAX_PAYLOAD_BYTES}
    digest = hashlib.sha256(json.dumps(oversized, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    rebuilt = replace(base, payload=oversized, sha256=digest)
    assert not rebuilt.verify_integrity()
    result = analyze_operational_evidence([rebuilt], now=base.observed_at)
    assert result.decision == "ABSTAIN" and not result.root_causes
    assert "CORRUPTED_EVIDENCE_DIGEST" in result.abstention_reasons


def test_normal_payload_uses_identical_canonical_digest_and_exact_size_limit():
    base = record()
    shape = {"note": ""}
    overhead = len(json.dumps(shape, separators=(",", ":")))
    value = {"note": "x" * (MAX_PAYLOAD_BYTES - overhead)}
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    bounded = replace(base, payload=value, sha256=hashlib.sha256(raw).hexdigest())
    assert len(raw) == MAX_PAYLOAD_BYTES and bounded.verify_integrity()
    assert base.verify_integrity()


def test_recursive_accidental_diagnostic_collection_fails_closed():
    data = {}
    data["self"] = data
    base = record()
    assert not replace(base, payload=data).verify_integrity()
    with pytest.raises(ValueError):
        build_evidence_record(source_kind="application_logs", target_service="local",
                              source_id="source", payload=data, observed_at=base.observed_at)
