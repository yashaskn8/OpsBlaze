"""A deployment timestamp is not an independent fault observation."""
from datetime import UTC, datetime, timedelta
from itertools import permutations

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


def record(i, stamp, *, mismatch=False, observed=NOW):
    return build_evidence_record(
        evidence_id=f"receipt-{i}", source_kind="deployment_config_change",
        target_service="orders", source_id="deployment-collector",
        observed_at=observed, ingested_at=NOW,
        payload={"change_detected": True, "config_mismatch": mismatch, "changed_at": stamp},
    )


def relations(rows):
    out = analyze_operational_evidence(rows, now=NOW, onset_time=NOW)
    return [r for r in out.temporal_relations if r["relation"] == "CHANGE_PRECEDED_DEGRADATION"]


@pytest.mark.parametrize("repeat", [1, 2, 8])
def test_repeated_temporal_evidence_cannot_establish_configuration_fault(repeat):
    stamp = (NOW - timedelta(minutes=2)).isoformat()
    repeated = [record(i, stamp) for i in range(repeat)]
    out = analyze_operational_evidence(repeated, now=NOW, onset_time=NOW)
    assert out.decision == "ABSTAIN"
    assert out.recommendations == ()


@pytest.mark.parametrize("bad_stamp", [
    (NOW + timedelta(hours=2)).isoformat(), (NOW - timedelta(hours=2)).isoformat(),
    (NOW + timedelta(seconds=15)).isoformat(), NOW.isoformat(),
    (NOW - timedelta(seconds=15)).replace(tzinfo=None).isoformat(), "invalid",
])
def test_latest_admissible_change_is_cited_independently_of_row_order(bad_stamp):
    direct = record("direct", None, mismatch=True)
    expected = (NOW - timedelta(minutes=1)).isoformat()
    records = [record(0, (NOW - timedelta(minutes=3)).isoformat()), record(1, expected), record(2, bad_stamp)]
    for order in permutations(records):
        actual = relations([direct, *order])
        assert [r["changed_at"] for r in actual] == [expected]
        assert actual[0]["evidence_id"] == "receipt-1"


def test_change_after_collector_observation_is_not_a_temporal_witness():
    direct = record("direct", None, mismatch=True)
    delayed = record(3, (NOW - timedelta(seconds=30)).isoformat(), observed=NOW - timedelta(seconds=45))
    assert not relations([direct, delayed])


def test_context_without_observed_incident_onset_is_not_proof_of_precedence():
    rows = [record("direct", None, mismatch=True), record(0, (NOW - timedelta(minutes=1)).isoformat())]
    out = analyze_operational_evidence(rows, now=NOW)
    assert not any(x["relation"] == "CHANGE_PRECEDED_DEGRADATION" for x in out.temporal_relations)
    assert out.root_causes  # a directly measured mismatch doesn't require inference about timing


def test_direct_mismatch_survives_repeated_polls_without_inflating_ordinal_strength():
    rows = [record(i, None, mismatch=True) for i in range(4)]
    single = analyze_operational_evidence(rows[:1], now=NOW, onset_time=NOW)
    repeated = analyze_operational_evidence(rows, now=NOW, onset_time=NOW)
    assert single.root_causes and repeated.root_causes
    assert single.hypotheses[0].ordinal_score == repeated.hypotheses[0].ordinal_score
    assert set(repeated.hypotheses[0].supporting_evidence_ids) == {r.evidence_id for r in rows}


def test_tied_time_selects_stable_measured_receipt_with_newest_eligible_time():
    stamp = (NOW - timedelta(minutes=2)).isoformat()
    records = [record("A", stamp), record("B", stamp), record("direct", None, mismatch=True)]
    assert {relations(order)[0]["evidence_id"] for order in permutations(records)} == {"receipt-B"}


@pytest.mark.parametrize("onset", [NOW + timedelta(minutes=2), NOW.replace(tzinfo=None)])
def test_unobserved_or_naive_onset_is_not_precedence(onset):
    records = [record("direct", None, mismatch=True), record("c", (NOW - timedelta(minutes=1)).isoformat())]
    out = analyze_operational_evidence(records, now=NOW, onset_time=onset)
    assert not any(r["relation"] == "CHANGE_PRECEDED_DEGRADATION" for r in out.temporal_relations)
    assert out.root_causes
