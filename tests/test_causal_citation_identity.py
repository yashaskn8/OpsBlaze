"""A causal receipt ID cannot denote conflicting observations or two modalities."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import permutations
from uuid import uuid4

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.runtime_causal import _evidence_rows_to_records
from backend.models import Evidence
from backend.probes.operational_gateway import OPS_SOURCE_VERSION, _build_excerpt

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
COLLISION = "same-receipt"


def receipt(kind, source, service, payload, *, identity=COLLISION, **kwargs):
    return build_evidence_record(source_kind=kind, source_id=source, target_service=service,
        payload=payload, evidence_id=identity, observed_at=NOW, ingested_at=NOW, **kwargs)


def assert_quarantined(report, key=COLLISION):
    assert report.decision == "ABSTAIN"
    assert "CONFLICTING_EVIDENCE_IDENTITY" in report.abstention_reasons
    assert report.recommendations == report.root_causes == ()
    assert all(key not in (*h.supporting_evidence_ids, *h.contradictory_evidence_ids) for h in report.hypotheses)
    assert report.evidence_summary["conflicting_identity_records"] >= 2


def test_shared_id_cannot_manufacture_cross_modal_confirmation():
    health = receipt("service_health", "health-collector", "orders",
                     {"status_code":503,"healthy":False,"body_fields":{"database":"contended"}})
    metric = receipt("timeseries_metrics", "metric-collector", "orders",
                     {"anomalous":True,"max_shift_score":3.0,"indicator_scores":{"db_lock":{"score":3.0}}})
    # Each mechanism by itself falls below the existing recommendation bar.
    assert analyze_operational_evidence([health], now=NOW).decision == "ABSTAIN"
    assert analyze_operational_evidence([metric], now=NOW).decision == "ABSTAIN"
    unrelated = receipt("service_health", "health-collector", "other",
                        {"status_code":200,"healthy":True}, identity="independent")
    for order in permutations((health,metric,unrelated)):
        assert_quarantined(analyze_operational_evidence(order, now=NOW))


def test_same_scope_different_digest_cannot_support_and_refute_itself():
    fault = receipt("service_health", "health-collector", "orders", {"status_code":503,"healthy":False})
    good = receipt("service_health", "health-collector", "orders", {"status_code":200,"healthy":True})
    assert fault.verify_integrity() and good.verify_integrity()
    for order in permutations((fault,good)):
        assert_quarantined(analyze_operational_evidence(order, now=NOW))


@pytest.mark.parametrize("mutated", [
    {"source_id":"different-collector"}, {"source_version":"different-version"},
    {"observed_at": NOW-timedelta(seconds=1)}, {"ingested_at":NOW+timedelta(seconds=1)},
    {"availability":"UNAVAILABLE"}, {"target_version":"new-version"},
    {"freshness_window_seconds":10}, {"target_service":"payments"},
])
def test_bounded_citation_mutations_cannot_alias_existing_artifact(mutated):
    original = receipt("service_health", "single-service-collector", "orders", {"status_code":503,"healthy":False})
    alias = replace(original, **mutated)
    assert original.verify_integrity() and alias.verify_integrity()
    for order in permutations((original,alias)):
        assert_quarantined(analyze_operational_evidence(order, now=NOW))


def test_identical_delivery_controls_keep_exact_existing_semantics():
    original = receipt("service_health", "single-service-collector", "orders", {"status_code":503,"healthy":False})
    once = analyze_operational_evidence([original], now=NOW)
    repeated = analyze_operational_evidence([original]*5, now=NOW)
    assert once.decision == repeated.decision == "RECOMMEND_RECOVERY"
    assert once.root_causes == repeated.root_causes
    assert once.recommendations == repeated.recommendations
    assert repeated.evidence_summary["fresh_valid"] == 5
    assert not repeated.abstention_reasons


def test_real_compact_gateway_receipt_retains_distinct_service_subobservations():
    collection = NOW
    oldest = NOW-timedelta(seconds=2)
    raw, ok = _build_excerpt({"kind":"service_health","services":{
        "orders":{"s":"D","c":503,"o":int(oldest.timestamp()*1000)},
        "payments":{"s":"D","c":500},
    }}, catalog_id="ops.health", target_id="checkout", revision="rev-1",
        observed=oldest, collected=collection, max_bytes=4096)
    assert ok
    row = Evidence(id=uuid4(),tenant_id="tenant",incident_id=uuid4(),target_id="checkout",source="ops.health",
                   source_version=OPS_SOURCE_VERSION,validity="VALID",observed_at=oldest,captured_at=collection,
                   redacted_excerpt=raw,sha256=sha256(raw.encode()).hexdigest())
    records, rejected = _evidence_rows_to_records([row],expected_revision="rev-1",expected_target_id="checkout")
    assert not rejected
    assert len(records)==2 and {r.evidence_id for r in records} == {str(row.id)}
    assert {r.observed_at for r in records} == {oldest,NOW}
    result = analyze_operational_evidence(records, now=NOW)
    assert result.decision == "RECOMMEND_RECOVERY"
    assert {r['service'] for r in result.root_causes} == {"orders","payments"}
    assert all(not r.auto_execute for r in result.recommendations)


def test_fanout_health_receipt_does_not_allow_two_values_for_same_service():
    first = receipt("service_health", "ops.health", "orders", {"status_code":503,"healthy":False},source_version=OPS_SOURCE_VERSION)
    second = receipt("service_health", "ops.health", "payments", {"status_code":500,"healthy":False},source_version=OPS_SOURCE_VERSION)
    collision = receipt("service_health", "ops.health", "orders", {"status_code":200,"healthy":True},source_version=OPS_SOURCE_VERSION)
    for order in permutations((first,second,collision)):
        assert_quarantined(analyze_operational_evidence(order, now=NOW))


def test_replaced_stale_service_does_not_make_unavailable_sibling_stale():
    cached = replace(receipt("service_health", "ops.health", "orders", {"status_code":200,"healthy":True},
                             source_version=OPS_SOURCE_VERSION), observed_at=NOW-timedelta(minutes=10))
    unavailable = receipt("service_health", "ops.health", "payments", {"reason":"COLLECTION_TIMEOUT"},
                          availability="UNAVAILABLE", source_version=OPS_SOURCE_VERSION)
    current = receipt("service_health", "ops.health", "orders", {"status_code":503,"healthy":False},
                      identity="new-receipt", source_version=OPS_SOURCE_VERSION)
    # Merely sharing the original raw artifact's citation must not change
    # the policy for a missing sibling or a genuinely replaced stale service.
    control = analyze_operational_evidence([cached,replace(unavailable,evidence_id="distinct-unavailable"),current],now=NOW)
    assert control.decision == "RECOMMEND_RECOVERY"
    actual = analyze_operational_evidence([cached,unavailable,current],now=NOW)
    assert actual.decision == control.decision
    assert actual.root_causes == control.root_causes
    assert "STALE_PRIMARY_TELEMETRY" not in actual.abstention_reasons
    # A real, unreplaced stale target remains a blocker.
    unreplaced = analyze_operational_evidence([cached,unavailable,replace(current,target_service="billing")],now=NOW)
    assert unreplaced.decision == "ABSTAIN"
    assert "STALE_PRIMARY_TELEMETRY" in unreplaced.abstention_reasons


@pytest.mark.parametrize("identity", [True, [], "", "  "])
def test_invalid_citation_identifier_cannot_be_a_supporting_receipt(identity):
    original = receipt("service_health", "health-collector", "orders", {"status_code":503,"healthy":False})
    invalid = replace(original,evidence_id=identity)
    result = analyze_operational_evidence([invalid],now=NOW)
    assert result.decision == "ABSTAIN"
    assert "INVALID_EVIDENCE_IDENTITY" in result.abstention_reasons
    assert result.recommendations == ()


def test_conflicting_digest_replay_quarantines_both_record_versions():
    original = receipt("service_health", "health-collector", "orders", {"status_code":503,"healthy":False})
    tampered = replace(original,payload={"status_code":200,"healthy":True})
    result = analyze_operational_evidence([original,tampered],now=NOW)
    assert_quarantined(result)
    assert "CORRUPTED_EVIDENCE_DIGEST" in result.abstention_reasons


@pytest.mark.parametrize("envelope_change", [{"ingested_at":NOW+timedelta(seconds=1)},
                                              {"source_version":"ops-collector-v1"}, {"source_id":"other-collector"}])
def test_aggregate_exception_requires_shared_collection_envelope(envelope_change):
    first = receipt("service_health", "ops.health", "orders", {"status_code":503,"healthy":False},source_version=OPS_SOURCE_VERSION)
    second = receipt("service_health", "ops.health", "payments", {"status_code":503,"healthy":False},source_version=OPS_SOURCE_VERSION)
    for order in permutations((first,replace(second,**envelope_change))):
        assert_quarantined(analyze_operational_evidence(order,now=NOW))
