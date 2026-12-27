"""Same authored transaction contract controls against original and fixed source.

These controlled perturbations measure evidence correctness, not fraud accuracy.
"""
from datetime import UTC, datetime, timedelta
import json

from backend.security_app_finance import (
    FinancialTransactionObservation, analyze_financial_transactions, compute_transaction_integrity_digest,
)

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)


def txn(i=0, **kwargs):
    raw = dict(txn_id=f"txn-{i}", tenant="scope", account_hash="account", counterparty_hash=f"cp-{i}",
               session_id="session", principal_hash="principal", amount=9500.0, currency="USD",
               channel="mobile", txn_type="transfer", mfa_verified=False, documented_exception="none",
               expected_ledger_delta=-9500., observed_ledger_delta=-9500., sequence_no=i+1,
               observed_at=NOW+timedelta(seconds=i*5))
    raw.update(kwargs)
    return FinancialTransactionObservation(**raw, integrity_sha256=compute_transaction_integrity_digest(raw))


def main():
    base = txn()
    cases = {
        "equal_delivery": ([base]*6, {}),
        "mixed_currency": ([txn(i, currency="USD" if i<2 else "EUR", amount=15000.) for i in range(4)], {}),
        "unbound_revoked_principal": ([txn(amount=100., expected_ledger_delta=-100., observed_ledger_delta=-100.,
                                           mfa_verified=True)], {"revoked_principals":{"principal"}}),
        "reconciliation_only": ([txn(amount=100., expected_ledger_delta=-100., observed_ledger_delta=-95.,
                                     mfa_verified=True)], {}),
        "signed_reversals": ([txn(i, amount=-10., txn_type="reversal", expected_ledger_delta=10.,
                                  observed_ledger_delta=10., mfa_verified=True) for i in range(3)], {}),
        "distant_activity": ([txn(i, observed_at=NOW+timedelta(hours=i)) for i in range(4)], {}),
        "conflicting_checksum": ([base]*4+[base.model_copy(update={"integrity_sha256":"f"*64})], {}),
    }
    observed = {}
    for name, (records, context) in cases.items():
        result, out = analyze_financial_transactions(tenant="scope", investigation_id="inv-replay",
                                                     transactions=records, **context)
        if result["effect_authorized"] is not False or out.effect_authorized is not False:
            raise ValueError("unexpected authority")
        observed[name] = {
            "findings": [{"category":f["category"], "signals":f["signals"],
                          "citations":f["citations"]} for f in result["findings"]],
            "transactions_evaluated":result["transactions_evaluated"],
            "valid_behavior_inputs":result.get("behavioral_transactions_evaluated"),
            "role_status":out.execution_status, "unique_input_ref_count":len(set(out.input_evidence_refs)),
            "effect_authorized":False,
        }
    print(json.dumps(observed, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
