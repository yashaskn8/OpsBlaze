"""Controlled monetary evidence contracts, not fraud labels or field metrics."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import random

import pytest

from backend.security_app_finance import (
    FinancialTransactionObservation,
    _activity_windows,
    analyze_financial_transactions,
    compute_transaction_integrity_digest,
    transaction_ref,
)

START = datetime(2026, 12, 28, tzinfo=UTC)
TENANT = "qualified-ledger"
WINDOW = timedelta(minutes=5)
THRESHOLD = Decimal(50_000)


def records(entries):
    result = []
    for i, (seconds, amount, verified) in enumerate(entries):
        row = FinancialTransactionObservation(
            txn_id=f"row-{i:04}", tenant=TENANT, account_hash="account", counterparty_hash="one-peer",
            session_id="session", principal_hash="principal", amount=amount, currency="USD", channel="api",
            txn_type="transfer", mfa_verified=verified, documented_exception="none", sequence_no=i + 1,
            expected_ledger_delta=-amount, observed_ledger_delta=-amount,
            observed_at=START + timedelta(seconds=seconds), integrity_sha256="0" * 64,
        )
        result.append(row.model_copy(update={"integrity_sha256": compute_transaction_integrity_digest(row.model_dump(mode="json"))}))
    return result


def reviewed(entries):
    rows = records(entries)
    result, out = analyze_financial_transactions(tenant=TENANT, investigation_id="witness-control", transactions=rows)
    assert not result["effect_authorized"] and not out.effect_authorized
    assert not (result["can_block_transactions"] or result["can_transfer_funds"] or result["can_modify_balances"])
    findings = result["findings"]
    refs = [] if not findings else findings[0]["signal_evidence_refs"]["abnormal_transaction_velocity"]
    if findings:
        assert len(findings) == 1 and findings[0]["category"] == "suspicious_observation"
        assert findings[0]["signals"] == ["abnormal_transaction_velocity"]
        check_refs(rows, refs)
    return rows, refs


def check_refs(rows, refs):
    witness = [r for r in rows if transaction_ref(r) in refs]
    assert len(witness) == len(refs) == len(set(refs)) <= 25
    assert sum((Decimal(str(r.amount)) for r in witness), Decimal(0)) >= THRESHOLD
    assert any(r.mfa_verified is False for r in witness)
    assert max(r.observed_at for r in witness) - min(r.observed_at for r in witness) <= WINDOW
    assert {r.currency for r in witness} == {"USD"}


@pytest.mark.parametrize("entries", [
    [(0, 100., False)] + [(i+1, 2000., i != 24) for i in range(25)],
    [(0, 100., False), (1, 1700., False)] + [(i+2, 2050., True) for i in range(24)],
    # The new maximum denial is *below* the former top-25 floor. The failed
    # monetary proof cache must still invalidate even without a top-25 increase.
    [(0, 100., False)] + [(i+1, 2050., True) for i in range(25)] + [(26, 1000., False)],
])
def test_bounded_monetary_witness_not_lost_to_oldest_denial(entries):
    _, refs = reviewed(entries)
    assert refs, "an eligible distinct-row bounded witness exists"


@pytest.mark.parametrize("entries", [
    [(0, 1700., False)] + [(i+1, 1700., True) for i in range(29)],
    [(i, 2400., True) for i in range(25)],
    [(0, 4000., False)] + [(301+i, 2400., True) for i in range(25)],
])
def test_no_witness_without_bounded_amount_and_live_denial(entries):
    assert reviewed(entries)[1] == []


def _reference_exists(rows):
    """Independent small oracle: enumerate each possible required denial.

    Given a required row, the best remaining positive rows are the 24 highest
    distinct amounts; enumerating each required denial is exhaustive for
    existence. No implementation heap, failed bound, or witness fallback.
    """
    for i, now in enumerate(rows):
        live = [r for r in rows[:i+1] if now.observed_at-r.observed_at <= WINDOW]
        legacy = sorted(live, key=lambda r: (Decimal(str(r.amount)), transaction_ref(r)), reverse=True)[:24]
        oldest = next((r for r in live if r.mfa_verified is False), None)
        if oldest is None:
            continue
        legacy_choice = {transaction_ref(r): r for r in [*legacy, oldest]}
        if sum((Decimal(str(r.amount)) for r in legacy_choice.values()), Decimal(0)) >= THRESHOLD:
            # Keep already-valid old witness rosters exactly when old choice
            # is valid at the first qualifying origin.
            return True, sorted(legacy_choice)
        for denied in live:
            if denied.mfa_verified is not False:
                continue
            others = sorted((Decimal(str(r.amount)) for r in live if r.txn_id != denied.txn_id), reverse=True)[:24]
            if Decimal(str(denied.amount)) + sum(others, Decimal(0)) >= THRESHOLD:
                return True, None
    return False, None


def test_bounded_heap_and_failed_proof_cache_match_independent_oracle():
    # Deterministic varied window sizes, expiry, ties and sparse MFA evidence;
    # none can take the counterparty-count or structuring-rule shortcut.
    for seed in range(32):
        rng = random.Random(seed)
        entries = [(0, 100., False)] + [(i+1, 2050., True) for i in range(25)]
        seconds = entries[-1][0]
        for _ in range(55):
            seconds += rng.choice((1, 2, 5, 30, 310))
            entries.append((seconds, rng.choice((100., 500., 1000., 1700., 1950., 2050., 2100., 3500., 55_000.)),
                            rng.choice((True, True, False, None))))
        rows = records(entries)
        expected, legacy_refs = _reference_exists(rows)
        supported, _, _ = _activity_windows(rows)
        refs = supported.get("abnormal_transaction_velocity", [])
        assert bool(refs) is expected, seed
        if refs:
            check_refs(rows, refs)
        if legacy_refs is not None:
            assert refs == legacy_refs, seed
