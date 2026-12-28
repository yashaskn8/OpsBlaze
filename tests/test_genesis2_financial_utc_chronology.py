"""Controlled, signed financial UTC-instant contracts; not fraud labels."""
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from backend.security_app_finance import (
    FinancialTransactionObservation,
    admit_financial_observations,
    analyze_financial_transactions,
    compute_transaction_integrity_digest,
    transaction_ref,
)

TENANT = "dst-ledger"
NEW_YORK = ZoneInfo("America/New_York")


def row(i, observed_at, **fields):
    observation = FinancialTransactionObservation(**({
        "txn_id": f"row-{i}", "tenant": TENANT, "account_hash": "account",
        "counterparty_hash": f"peer-{i}", "session_id": "session", "principal_hash": "principal",
        "amount": 9000., "currency": "USD", "channel": "api", "txn_type": "transfer",
        "mfa_verified": False, "documented_exception": "none", "expected_ledger_delta": -9000.,
        "observed_ledger_delta": -9000., "sequence_no": i + 1, "observed_at": observed_at,
        "integrity_sha256": "0" * 64,
    } | fields))
    return observation.model_copy(update={"integrity_sha256": compute_transaction_integrity_digest(observation.model_dump(mode="json"))})


def review(rows, **kwargs):
    report, output = analyze_financial_transactions(tenant=TENANT, investigation_id="utc-control", transactions=list(rows), **kwargs)
    assert not report["effect_authorized"] and not output.effect_authorized
    assert not (report["can_block_transactions"] or report["can_transfer_funds"] or report["can_modify_balances"])
    return report


def suspicious(report):
    return [item for item in report["findings"] if item["category"] == "suspicious_observation"]


def verify_witnesses(rows, findings):
    for item in findings:
        for refs in item["signal_evidence_refs"].values():
            times = [r.observed_at.astimezone(UTC) for r in rows if transaction_ref(r) in refs]
            assert len(times) == len(refs) == len(set(refs))
            assert max(times) - min(times) <= timedelta(minutes=5)


def test_fall_fold_does_not_merge_distant_transaction_batches():
    rows = [row(i, datetime(2022, 11, 6, 1, 30 + i % 3, tzinfo=NEW_YORK, fold=i // 3)) for i in range(6)]
    assert (rows[-1].observed_at.astimezone(UTC)-rows[0].observed_at.astimezone(UTC)) == timedelta(minutes=62)
    report = review(rows)
    assert report["behavioral_transactions_evaluated"] == 6
    assert suspicious(report) == []
    assert review(rows[::-1]) == report
    admitted = admit_financial_observations(rows[::2] + rows[1::2], TENANT)
    assert [r.txn_id for r in admitted.valid] == [r.txn_id for r in rows]


def test_spring_forward_keeps_real_five_minute_window():
    rows = [row(i, datetime(2022, 3, 13, 1 if i<3 else 3, 57+i if i<3 else i-3, tzinfo=NEW_YORK)) for i in range(6)]
    elapsed = rows[-1].observed_at.astimezone(UTC)-rows[0].observed_at.astimezone(UTC)
    assert elapsed == timedelta(minutes=5)
    findings = suspicious(review(rows[::-1]))
    item, = findings
    assert item["signals"] == ["abnormal_transaction_velocity", "transaction_structuring_indicator"]
    verify_witnesses(rows, findings)


def test_equal_utc_instant_with_signed_equivalent_offset_collapses_semantically():
    utc = datetime(2022, 11, 6, 6, 30, tzinfo=UTC)
    a = row(0, utc)
    b = row(0, utc.astimezone(NEW_YORK))
    assert a.observed_at.astimezone(UTC) == b.observed_at.astimezone(UTC)
    assert a.integrity_sha256 != b.integrity_sha256  # both original encodings retain their checksum
    assert a.model_dump(mode="json")["observed_at"] != b.model_dump(mode="json")["observed_at"]
    first = admit_financial_observations([a, b], TENANT)
    second = admit_financial_observations([b, a], TENANT)
    assert len(first.valid) == 1 and first.exact_duplicates_collapsed == 1
    assert first.quarantined_deliveries == 0 and not first.integrity_failures
    assert first.valid[0].model_dump(mode="json") == second.valid[0].model_dump(mode="json")
    assert first.valid[0].model_dump(mode="json") in (a.model_dump(mode="json"), b.model_dump(mode="json"))
    assert compute_transaction_integrity_digest(first.valid[0].model_dump(mode="json")) == first.valid[0].integrity_sha256


def test_equivalent_offset_invalid_checksum_or_changed_material_fields_remain_quarantined():
    utc = datetime(2022, 11, 6, 6, 30, tzinfo=UTC)
    a = row(0, utc)
    b = row(0, utc.astimezone(NEW_YORK)).model_copy(update={"integrity_sha256": "a" * 64})
    c = row(0, utc.astimezone(NEW_YORK), amount=9999.)
    for alternate in (b, c):
        admission = admit_financial_observations([a, alternate], TENANT)
        assert not admission.valid and admission.quarantined_deliveries == 2 and admission.integrity_failures


def test_distinct_folds_same_local_clock_are_not_duplicate_receipts():
    a = row(0, datetime(2022, 11, 6, 1, 30, tzinfo=NEW_YORK, fold=0))
    b = row(0, datetime(2022, 11, 6, 1, 30, tzinfo=NEW_YORK, fold=1))
    assert a.observed_at == b.observed_at  # Python wall datetime equality is not instant equality
    assert a.observed_at.astimezone(UTC) != b.observed_at.astimezone(UTC)
    admission = admit_financial_observations([a, b], TENANT)
    assert not admission.valid and admission.quarantined_deliveries == 2
    assert admission.exact_duplicates_collapsed == 0 and admission.integrity_failures


def test_same_instant_distinct_identities_preserved_and_out_of_order_deterministic():
    utc = datetime(2022, 11, 6, 6, 30, tzinfo=UTC)
    rows = [row(i, utc.astimezone(zone)) for i, zone in enumerate((UTC, NEW_YORK, UTC, NEW_YORK, UTC, NEW_YORK))]
    admitted = admit_financial_observations(rows[::-1], TENANT)
    assert len(admitted.valid) == 6 and admitted.exact_duplicates_collapsed == 0
    assert [r.txn_id for r in admitted.valid] == [r.txn_id for r in rows]
    findings = suspicious(review(rows[::-1]))
    assert findings == suspicious(review(rows))
    item, = findings
    assert item["signals"] == ["abnormal_transaction_velocity", "transaction_structuring_indicator"]
    verify_witnesses(rows, findings)


def test_unrepresentable_utc_timestamp_quarantines_original_identity():
    invalid_time = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=1)))
    invalid = row(0, invalid_time)
    valid = row(0, datetime(2022, 1, 1, tzinfo=UTC))
    alone = admit_financial_observations([invalid], TENANT)
    assert not alone.valid and alone.quarantined_deliveries == 1 and alone.integrity_failures
    conflict = admit_financial_observations([invalid, valid], TENANT)
    assert not conflict.valid and conflict.quarantined_deliveries == 2
    result = review([invalid])
    assert result["behavioral_transactions_evaluated"] == 0
    assert [item["category"] for item in result["findings"]] == ["monitoring_impairment"]


def test_unrepresentable_risk_timestamp_rejected_and_valid_elapsed_time_retained():
    record = row(0, datetime(2022, 11, 6, 1, 15, tzinfo=NEW_YORK, fold=1), time_precision_seconds=60)
    with pytest.raises(ValueError):
        review([record], identity_risk_since={"principal": "0001-01-01T00:00:00+01:00"})
    result = review([record], identity_risk_since={"principal": "2022-11-06T06:14:00+00:00"})
    item, = suspicious(result)
    assert item["signals"] == ["account_session_inconsistency"]
    assert suspicious(review([record], identity_risk_since={"principal": "2022-11-06T06:14:01+00:00"})) == []


def test_serialized_signed_timestamp_must_bind_same_instant():
    # Pinned Pydantic's JSON datetime serializer truncates a subminute UTC
    # offset. Its digest therefore authenticates an instant different from the
    # Python model value unless the two clocks are checked at admission.
    original = datetime(2022, 1, 1, tzinfo=timezone(timedelta(hours=5, seconds=30)))
    record = row(0, original)
    wire = record.model_dump(mode="json")
    assert datetime.fromisoformat(wire["observed_at"]).astimezone(UTC) != original.astimezone(UTC)
    assert record.integrity_sha256 == compute_transaction_integrity_digest(wire)
    admission = admit_financial_observations([record], TENANT)
    assert not admission.valid and admission.quarantined_deliveries == 1 and admission.integrity_failures
