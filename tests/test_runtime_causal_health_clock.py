"""Gateway/decoder health chronology contract: no stale-fresh conflation."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.runtime_causal import _evidence_rows_to_records
from backend.models import Evidence
from backend.probes import operational_gateway
from backend.probes.operational_gateway import OPS_SOURCE_VERSION,_build_excerpt
from backend.probes.operational_targets import OperationalTargetConfig

NOW=datetime(2026,12,28,8,tzinfo=UTC)
OLD=NOW-timedelta(minutes=10)


def persisted(services,observed,*,collected=NOW):
    text,ok=_build_excerpt({"kind":"service_health","services":services},catalog_id="ops.health",
                           target_id="checkout",revision="rev-1",observed=observed,
                           collected=collected,max_bytes=4096)
    assert ok
    return Evidence(id=uuid4(),tenant_id="tenant",incident_id=uuid4(),target_id="checkout",
                    source="ops.health",source_version=OPS_SOURCE_VERSION,validity="VALID",
                    observed_at=observed,captured_at=collected,
                    redacted_excerpt=text,sha256=sha256(text.encode()).hexdigest())


@pytest.mark.asyncio
async def test_actual_gateway_mixed_cached_and_current_receipt_preserves_service_clocks(monkeypatch):
    async def fake(service,url,*,timeout_seconds,now):
        timestamp=OLD if service=="cached" else now
        return build_evidence_record(source_kind="service_health",target_service=service,
            source_id="local-test",observed_at=timestamp,ingested_at=now,
            payload={"status_code":503,"healthy":False,"health_state":"DEGRADED",
                     "latency_ms":2.0,"transport_error":None,"body_fields":{}})
    monkeypatch.setattr(operational_gateway,"collect_http_health",fake)
    cfg=OperationalTargetConfig(tenant_id="tenant",target_id="checkout",service_archetype="edge",
                                health_endpoints={"cached":"http://localhost/cache",
                                                  "current":"http://localhost/current"},
                                dependencies=(),revision="rev-1")
    body,validity,oldest=await operational_gateway._collect_operational_payload(None,"ops.health",cfg,NOW,2000)
    assert validity=="VALID" and oldest==OLD
    assert "o" in body["services"]["cached"] and "o" not in body["services"]["current"]
    records,rejected=_evidence_rows_to_records([persisted(body["services"],oldest)],
                                              expected_revision="rev-1",expected_target_id="checkout")
    assert not rejected
    by={r.target_service:r for r in records}
    assert by["cached"].observed_at==OLD and by["cached"].freshness(NOW)=="STALE"
    assert by["current"].observed_at==NOW and by["current"].freshness(NOW)=="FRESH"


@pytest.mark.parametrize("bad_stamp",[None,"bad",True,-1,10**400,
                                      int((NOW+timedelta(seconds=1)).timestamp()*1000),
                                      int((OLD-timedelta(seconds=1)).timestamp()*1000)])
def test_explicit_malformed_or_out_of_receipt_clock_rejects_row_atomically(bad_stamp):
    row=persisted({"valid":{"s":"D"},"invalid":{"s":"D","o":bad_stamp}},OLD)
    records,rejected=_evidence_rows_to_records([row],expected_revision="rev-1",expected_target_id="checkout")
    assert records==[]
    assert rejected==[str(row.id)]


def test_unbound_aggregate_only_older_clock_cannot_upgrade_health_freshness():
    row=persisted({"cached":{"s":"D"}},OLD)
    records,rejected=_evidence_rows_to_records([row],expected_revision="rev-1",expected_target_id="checkout")
    # Conservative read of older synthetic/historical compact receipts: absent
    # per-service timestamps cannot make an otherwise unbound old row fresh.
    assert not rejected and len(records)==1
    assert records[0].observed_at==OLD and records[0].freshness(NOW)=="STALE"


def test_invalid_health_structure_is_quarantined_not_an_exception():
    row=persisted({"valid":{"s":"H"},"bad":{"s":[]}},NOW)
    records,rejected=_evidence_rows_to_records([row],expected_revision="rev-1",expected_target_id="checkout")
    assert records==[]
    assert rejected==[str(row.id)]


@pytest.mark.parametrize("services,observed,collected",[
    ({"cached":{"s":"D","o":int((OLD+timedelta(seconds=2)).timestamp()*1000)}},OLD,NOW),
    ({"future":{"s":"H"}},NOW,OLD),
    ({"malformed":["H"]},NOW,NOW),
    ({"checkout":{"ok":"false"}},NOW,NOW),
])
def test_current_receipt_rejects_conflicting_clock_or_non_observation_shape(services,observed,collected):
    row=persisted(services,observed,collected=collected)
    records,rejected=_evidence_rows_to_records([row],expected_revision="rev-1",expected_target_id="checkout")
    assert records==[]
    assert rejected==[str(row.id)]
