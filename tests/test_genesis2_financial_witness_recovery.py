"""Controlled, local financial witness-window semantics, not fraud labels."""
from datetime import UTC, datetime, timedelta

from backend.security_app_finance import (
    FinancialTransactionObservation,
    analyze_financial_transactions,
    compute_transaction_integrity_digest,
)

BEGIN = datetime(2026, 12, 20, 12, tzinfo=UTC)
TENANT = "genesis-ledger"


def record(index, amount, **fields):
    row = FinancialTransactionObservation(**({
        "txn_id": f"transaction-{index}", "tenant": TENANT, "account_hash": "ledger-account",
        "counterparty_hash": "same-recipient", "session_id": "review-session", "principal_hash": "principal",
        "amount": amount, "currency": "USD", "channel": "api", "txn_type": "transfer",
        "mfa_verified": False, "documented_exception": "none",
        "expected_ledger_delta": -amount, "observed_ledger_delta": -amount,
        "sequence_no": index + 1, "observed_at": BEGIN + timedelta(seconds=index),
        "integrity_sha256": "0" * 64,
    } | fields))
    return row.model_copy(update={"integrity_sha256": compute_transaction_integrity_digest(row.model_dump(mode="json"))})


def review(rows):
    report, out = analyze_financial_transactions(tenant=TENANT, investigation_id="local-witness", transactions=rows)
    assert not report["can_transfer_funds"] and not report["can_block_transactions"]
    assert not report["effect_authorized"] and not out.effect_authorized
    return report, out


def test_later_qualified_amount_witness_is_not_suppressed_by_earlier_broad_volume():
    early = [record(i, 1000.) for i in range(50)]
    # At the first total >=50k the exact bounded witness can establish at
    # most 25k (25 distinct rows). All activity uses one counterparty, so
    # counterparty-count and structure rules cannot substitute their signals.
    insufficient, status = review(early)
    assert insufficient["findings"] == []
    assert "unusual_volume_without_sufficient_corroboration" in status.confidence_limitations
    late = record(50, 55_000.)
    result, _ = review(early + [late])
    finding, = result["findings"]
    assert finding["signals"] == ["abnormal_transaction_velocity"]
    assert finding["category"] == "suspicious_observation"
    refs = finding["signal_evidence_refs"]["abnormal_transaction_velocity"]
    assert len(refs) <= 25 and len(refs) == len(set(refs))
    assert "txn:ledger-account:transaction-50" in refs
    witnessed = [row for row in early + [late] if f"txn:{row.account_hash}:{row.txn_id}" in refs]
    assert sum(row.amount for row in witnessed) >= 50_000
    assert any(row.mfa_verified is False for row in witnessed)
    assert all(row.currency == "USD" for row in witnessed)


def test_later_unverified_currency_or_missing_mfa_does_not_substitute():
    early = [record(i, 1000., mfa_verified=None) for i in range(50)]
    result, out = review(early + [record(50, 55_000., currency="EUR"), record(51, 60_000., mfa_verified=None)])
    assert not result["findings"]
    assert "mfa_evidence_absent" in out.missing_information


def test_expired_window_cannot_testify_and_exact_redelivery_cannot_add_amount():
    early = [record(i, 1000.) for i in range(50)]
    later = record(50, 49_000., observed_at=BEGIN + timedelta(days=1))
    report, _ = review(early + [later, later])
    assert not report["findings"]
    assert report["exact_duplicates_collapsed"] == 1


def test_cached_failed_amount_ceiling_matches_exhaustive_live_window_checks():
    import random
    from decimal import Decimal
    from heapq import nlargest

    from backend.security_app_finance import _activity_windows, transaction_ref

    # Exact reference replay on all live valid rows, no heap/cache shortcut.
    # Single counterparty and values outside the structuring range isolate
    # monetary witnesses. The chronology deliberately has gaps/expirations.
    def oracle(rows):
        unqualified = False
        for i, row in enumerate(rows):
            live = [r for r in rows[:i+1] if row.observed_at - r.observed_at <= timedelta(minutes=5)]
            failed = next((r for r in live if r.mfa_verified is False), None)
            if failed is None or sum(Decimal(str(r.amount)) for r in live) < 50_000:
                continue
            chosen = {transaction_ref(r): r for r in nlargest(24, live,
                key=lambda r: (Decimal(str(r.amount)), transaction_ref(r)))}
            chosen[transaction_ref(failed)] = failed
            if sum(Decimal(str(r.amount)) for r in chosen.values()) >= 50_000:
                return {"abnormal_transaction_velocity": sorted(chosen)}, [], unqualified
            unqualified = True
        return {}, [], unqualified

    checked = 0
    for seed in range(32):
        rng = random.Random(seed)
        # A cacheable broad but unprovable first window.
        rows = [record(i, 1000.) for i in range(50)]
        when = rows[-1].observed_at
        for i in range(50, 180):
            when += timedelta(seconds=rng.choice((1, 2, 4, 60, 310)))
            amount = rng.choice((100., 500., 950., 1000., 1500., 2000., 3500., 55_000.))
            if rng.random() > .97:
                amount = 60_000.
            rows.append(record(i, amount, observed_at=when, mfa_verified=rng.choice((False, None))))
        assert _activity_windows(rows) == oracle(rows)
        checked += 1
    assert checked == 32
