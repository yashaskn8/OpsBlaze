"""Admission invariants for current operational evidence, independent of RCA ranking labels."""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.investigator.runtime_causal import _evidence_rows_to_records
from backend.models import Evidence
from backend.probes.operational_gateway import (
    OPS_KIND,
    OPS_SOURCE_VERSION,
    _build_excerpt,
)


def receipt(source, kind, *, target="orders", validity="VALID"):
    now = datetime.now(UTC)
    payload = {"kind": kind, "services": {"orders": {"s": "H"}}, "edges": [],
               "entries": [], "ok": True, "service": "orders", "sat": False,
               "changed": False, "mismatch": False, "process_running": True}
    raw, ok = _build_excerpt(payload, catalog_id=source, target_id=target, revision="v2",
                             observed=now, collected=now, max_bytes=512)
    assert ok
    return Evidence(id=uuid4(), source=source, source_version=OPS_SOURCE_VERSION,
                    target_id=target, validity=validity, observed_at=now, captured_at=now,
                    redacted_excerpt=raw, sha256=sha256(raw.encode()).hexdigest())


@pytest.mark.parametrize("source", sorted(OPS_KIND))
def test_each_collector_preserves_own_modality_and_rejects_all_others(source):
    good = receipt(source, OPS_KIND[source])
    bad = [receipt(source, kind) for kind in OPS_KIND.values() if kind != OPS_KIND[source]]
    records, rejected = _evidence_rows_to_records([good, *bad], expected_revision="v2",
                                                   expected_target_id="orders")
    assert [r.evidence_id for r in records] == [str(good.id)]
    assert records[0].source_kind == OPS_KIND[source]
    assert rejected == [str(r.id) for r in bad]


@pytest.mark.parametrize("validity", ["VALID", "INVALID"])
def test_valid_digest_and_shared_revision_cannot_cross_investigated_target(validity):
    wrong = receipt("ops.health", "service_health", target="billing", validity=validity)
    good = receipt("ops.health", "service_health", validity=validity)
    records, rejected = _evidence_rows_to_records([wrong, good], expected_revision="v2",
                                                   expected_target_id="orders")
    assert [r.evidence_id for r in records] == [str(good.id)]
    assert rejected == [str(wrong.id)]
