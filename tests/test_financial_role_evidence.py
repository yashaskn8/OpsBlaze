"""Controlled Agent16 evidence semantics (not a fraud accuracy population)."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.evaluation.banking_reference_env import (
    build_banking_qualification_fixtures,
)
from backend.security_app_finance import (
    FinancialTransactionObservation,
    admit_financial_observations,
    analyze_financial_transactions,
    compute_transaction_integrity_digest,
)

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)


def txn(i=0, **kwargs):
    raw = {"txn_id": f"txn-{i}", "tenant": "scope", "account_hash": "account",
               "counterparty_hash": f"cp-{i}", "session_id": "session", "principal_hash": "principal",
               "amount": 9500.0, "currency": "USD", "channel": "mobile", "txn_type": "transfer",
               "mfa_verified": False, "documented_exception": "none",
               "expected_ledger_delta": -9500.0, "observed_ledger_delta": -9500.0,
               "sequence_no": i + 1, "observed_at": NOW + timedelta(seconds=i * 5),
               "integrity_sha256": "a" * 64}
    raw.update(kwargs)
    r = FinancialTransactionObservation(**raw)
    return r.model_copy(update={"integrity_sha256": compute_transaction_integrity_digest(r.model_dump(mode="json"))})


def run(*rows, **context):
    report, out = analyze_financial_transactions(tenant="scope", investigation_id="inv-fin", transactions=list(rows), **context)
    assert not report["can_transfer_funds"] and not report["can_modify_balances"] and not report["can_block_transactions"]
    assert not report["effect_authorized"] and not out.effect_authorized
    return report, out


def suspicious(report):
    return [f for f in report["findings"] if f["category"] == "suspicious_observation"]


def test_exact_redelivery_never_manufactures_transaction_activity():
    r = txn()
    one, first = run(r)
    many, output = run(r, r, r, r, r, r)
    assert not suspicious(one) and not suspicious(many)
    assert many["transactions_received"] == 6
    assert many["transactions_evaluated"] == many["behavioral_transactions_evaluated"] == 1
    assert many["exact_duplicates_collapsed"] == 5
    assert many["account_assessments"] == one["account_assessments"]
    assert output.input_evidence_refs == first.input_evidence_refs == ("txn:account:txn-0",)


def test_mixed_units_cannot_be_summed_into_currency_policy_threshold():
    rows = [txn(i, amount=15_000.0, currency="USD" if i < 2 else "EUR") for i in range(4)]
    result, out = run(*rows)
    assert not suspicious(result)
    acct, = result["account_assessments"]
    assert acct["total_amount"] is None
    assert acct["total_amount_by_currency"] == {"USD": "30000.0", "EUR": "30000.0"}
    assert "qualified_currency_rule_absent" in out.missing_information
    assert out.execution_status == "abstained"


def test_positive_policy_evidence_is_retained_and_bound_to_exact_witnesses():
    rows = [txn(i) for i in range(4)]
    rows.append(txn(4, amount=50_000., currency="EUR"))
    result, out = run(*rows)
    finding, = suspicious(result)
    expected = [f"txn:account:txn-{i}" for i in range(4)]
    assert finding["signal_evidence_refs"]["transaction_structuring_indicator"] == expected
    assert finding["citations"] == expected
    assert finding["total_amount"] is None
    assert finding["total_amount_by_currency"] == {"USD": "38000.0", "EUR": "50000.0"}
    assert out.execution_status == "completed"


def test_corrupted_or_conflicting_receipts_are_inspected_but_not_behavioral_evidence():
    valid = txn(0)
    bad = valid.model_copy(update={"integrity_sha256": "b" * 64})
    changed = txn(0, amount=12345.0)
    independent = txn(1)
    result, out = run(valid, bad, changed, independent)
    assert result["transactions_evaluated"] == 2
    assert result["behavioral_transactions_evaluated"] == 1
    assert result["quarantined_deliveries"] == 3
    assert "txn-0" in result["integrity_failures"]
    assert "duplicate_conflict:txn-0" in result["integrity_failures"]
    assert out.input_evidence_refs == ("txn:account:txn-1",)
    integrity, = result["findings"]
    assert integrity["category"] == "monitoring_impairment" and integrity["citations"] == []
    assert not suspicious(result)


def test_ambiguous_serialized_transaction_references_quarantine_both_owners():
    a = txn(0, account_hash="a:b", txn_id="c")
    b = txn(1, account_hash="a", txn_id="b:c")
    result, output = run(a, b)
    assert result["ambiguous_references"] == 2
    assert result["transactions_evaluated"] == 2 and result["behavioral_transactions_evaluated"] == 0
    assert output.execution_status == "abstained" and not output.input_evidence_refs
    # The same account-scoped ID in different noncolliding account ledgers is not inherently a conflict.
    both = admit_financial_observations([txn(0, account_hash="a"), txn(0, account_hash="b")], "scope")
    assert len(both.valid) == 2


def test_bare_revocations_never_claim_session_misuse_and_risk_must_precede_evidence():
    r = txn(0, mfa_verified=True, amount=100.0, observed_ledger_delta=-100.0, expected_ledger_delta=-100.0)
    result, out = run(r, revoked_principals={"principal"}, compromised_principals={"principal"})
    assert not suspicious(result)
    assert "unversioned_principal_claims_not_session_or_compromise_confirmation" in out.confidence_limitations
    future, _ = run(r, identity_risk_since={"principal": (NOW + timedelta(seconds=1)).isoformat()})
    earlier, eo = run(r, identity_risk_since={"principal": (NOW - timedelta(seconds=1)).isoformat()})
    assert not suspicious(future)
    assert suspicious(earlier)[0]["signals"] == ["account_session_inconsistency"]
    assert "time_qualified_principal_risk_is_not_same_session_reuse_or_confirmed_compromise" in eo.confidence_limitations
    coarse = txn(0, time_precision_seconds=3600, amount=100., expected_ledger_delta=-100.0,
                 observed_ledger_delta=-100.0, mfa_verified=True)
    result, _ = run(coarse, identity_risk_since={"principal": (NOW - timedelta(seconds=1)).isoformat()})
    assert not suspicious(result)


def test_sequence_missingness_and_signed_reversals_are_not_security_events():
    rows = [txn(i, txn_type="reversal", amount=-10.0, expected_ledger_delta=10.0,
                observed_ledger_delta=10.0, mfa_verified=True, sequence_no=2*i+1) for i in range(3)]
    result, out = run(*rows)
    assert not result["findings"]
    assert "sequence_gap_requires_complete_ledger" in out.missing_information
    assert out.execution_status == "abstained"


def test_reconciliation_arithmetic_is_operational_and_uses_actual_difference_witness():
    r = txn(0, amount=100.0, expected_ledger_delta=-100.0, observed_ledger_delta=-99.99, mfa_verified=True)
    good, _ = run(r)
    assert not good["findings"]  # exact decimal cent boundary; no float subtraction artifact
    bad = txn(1, amount=100.0, expected_ledger_delta=-100.0, observed_ledger_delta=-95.0, mfa_verified=True)
    result, _ = run(r, bad)
    finding, = result["findings"]
    assert finding["category"] == "operational_failure"
    assert finding["signals"] == ["reconciliation_anomaly"]
    assert finding["citations"] == ["txn:account:txn-1"]


def test_short_window_and_source_precision_not_whole_history():
    distant = [txn(i, observed_at=NOW + timedelta(hours=i)) for i in range(4)]
    close = [txn(i) for i in range(4)]
    coarse = [txn(i, time_precision_seconds=3600) for i in range(4)]
    assert not suspicious(run(*distant)[0])
    assert suspicious(run(*close)[0])
    result, out = run(*coarse)
    assert not suspicious(result) and out.execution_status == "abstained"
    assert "source_time_resolution_insufficient_for_precise_behavioral_window" in out.missing_information


def test_unknown_attestations_are_not_invented_and_integrity_hash_stays_compatible():
    raw = {"txn_id": "unknown", "tenant": "scope", "account_hash": "account", "amount": 10.0, "observed_at": NOW,
               "integrity_sha256": "f"*64}
    r = FinancialTransactionObservation(**raw)
    assert r.mfa_verified is None and r.documented_exception is None
    r = txn(0, session_id=None, principal_hash=None, mfa_verified=None, documented_exception=None,
            expected_ledger_delta=None, observed_ledger_delta=None, sequence_no=None, currency=None)
    result, out = run(r)
    assert not result["findings"] and out.execution_status == "abstained"
    assert result["account_assessments"][0]["total_amount"] is None
    explicit = txn(9)
    old_wire = explicit.model_dump(mode="json", exclude={"time_precision_seconds"})
    assert compute_transaction_integrity_digest(old_wire) == explicit.integrity_sha256


def test_direct_role_revalidates_bypassed_models_and_overlarge_batches():
    r = txn()
    malformed = r.model_copy(update={"amount": float("inf")})
    result, out = run(malformed, r)
    assert result["quarantined_deliveries"] == 2 and not out.input_evidence_refs
    assert result["transactions_evaluated"] == 1
    with pytest.raises(ValueError, match="50,000"):
        admit_financial_observations([r]*50_001, "scope")
    with pytest.raises(PermissionError, match="cross-tenant"):
        admit_financial_observations([r], "elsewhere")


def test_preexisting_banking_financial_reference_cases_preserve_positive_and_legitimate_review():
    rows = [f for f in build_banking_qualification_fixtures(tenant="scope", until=NOW) if f.financial_transactions]
    assert len(rows) == 3
    for fixture in rows:
        result, _out = run(*fixture.financial_transactions)
        if fixture.family == "transaction_anomaly":
            assert suspicious(result)
            operational, = [f for f in result["findings"] if f["category"] == "operational_failure"]
            assert operational["signals"] == ["reconciliation_anomaly"]
        elif fixture.family == "legitimate_unusual_activity":
            assert result["legitimate_unusual_preserved"] == ["acct-corp-payroll"]
            assert not result["findings"]
        else:
            assert not result["findings"]
        assert result["behavioral_transactions_evaluated"] == len(fixture.financial_transactions)


def test_control_plane_only_authoritatively_binds_digest_valid_financial_observations():
    from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
    good = txn(0, amount=100.0, expected_ledger_delta=-100.0, observed_ledger_delta=-100.0, mfa_verified=True)
    bad = txn(1).model_copy(update={"integrity_sha256":"0"*64})
    result = AgenticDefenseControlPlane().investigate_omega_x(
        tenant="scope", investigation_id="inv-primary-fin", events=[],
        financial_transactions=[good, bad], until=NOW + timedelta(minutes=1),
        freshness_report={"checked": True}, budget=ExecutionBudget(max_concurrency=1, max_steps=64))
    fin = result["financial_transaction_intelligence"]
    assert fin["transactions_evaluated"] == 2
    assert fin["behavioral_transactions_evaluated"] == 1
    assert not suspicious(fin)
    authoritative = result["agent_outputs"]["independent_verification"]["input_evidence_refs"]
    assert "txn:account:txn-0" in authoritative
    assert "txn:account:txn-1" not in authoritative
    assert not result["effect_authorized"]
