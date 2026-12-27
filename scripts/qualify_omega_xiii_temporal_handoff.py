"""Seven exposed, inert as-of controls at the extended investigation entry point.
Run this same file with PYTHONPATH set to each candidate checkout, compare by case.
No financial instrument, account, service or external target is accessed.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.security_app_finance import (
    FinancialTransactionObservation,
    compute_transaction_integrity_digest,
)
from backend.security_ingest import SecurityEventV2

T = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)
R = T + timedelta(minutes=1)


def ev(id, seconds, action, outcome):
    return SecurityEventV2(
        version=2,
        tenant="bank-fixture",
        source="fixture-idp",
        asset="fictional-host",
        principal_hash="actor",
        event_id=id,
        observed=T + timedelta(seconds=seconds),
        kind="identity",
        action=action,
        outcome=outcome,
    )


def txn(id, sec):
    t = FinancialTransactionObservation(
        txn_id=id,
        tenant="bank-fixture",
        account_hash="account",
        counterparty_hash="peer",
        session_id="s",
        principal_hash="actor",
        amount=10.0,
        currency="USD",
        channel="mobile",
        txn_type="payment",
        mfa_verified=True,
        expected_ledger_delta=10.0,
        observed_ledger_delta=10.0,
        sequence_no=1,
        observed_at=T + timedelta(seconds=sec),
        integrity_sha256="a" * 64,
    )
    return t.model_copy(
        update={
            "integrity_sha256": compute_transaction_integrity_digest(
                t.model_dump(mode="json")
            )
        }
    )


def evaluate():
    normal = [ev("e" + str(n), n, "login", "failure") for n in (1, 2, 3)] + [
        ev("e4", 10, "privilege", "success")
    ]
    future = txn("ordinary-future", 61)
    cases = [
        ("past_payment_linked", normal, [txn("past", 20)], {}),
        ("payment_before_link", normal, [txn("prior", 8)], {}),
        ("future_payment_linked", normal, [future], {}),
        (
            "payment_after_revoke_only",
            [ev("r", 10, "token_revoke", "success")],
            [txn("post", 20)],
            {},
        ),
        (
            "revoked_source",
            normal,
            [txn("post", 20)],
            {"revoked_sources": {"fixture-idp"}},
        ),
        ("duplicate_auth", normal[:1] * 4 + normal[-1:], [txn("post", 20)], {}),
        (
            "future_change",
            normal[:3] + [ev("e4", 65, "privilege", "success")],
            [txn("post", 20)],
            {},
        ),
    ]
    results = []
    for name, events, tx, kw in cases:
        report = AgenticDefenseControlPlane().investigate_omega_x(
            tenant="bank-fixture",
            investigation_id="offline-review",
            until=R,
            events=events,
            financial_transactions=tx,
            budget=ExecutionBudget(max_concurrency=1, max_steps=64),
            **kw,
        )
        stats = report["financial_transaction_intelligence"]
        results.append(
            {
                "case": name,
                "identity_pattern": any(
                    "credential_compromise_pattern" in o["signals"]
                    for o in report["identity_intelligence"]
                ),
                "finance_input": stats["transactions_evaluated"],
                "finance_flag": any(
                    "account_session_inconsistency" in o["signals"]
                    for o in stats["findings"]
                ),
                "verification": report["independent_verification"]["verdict"],
                "future_excluded": report["telemetry_integrity"]
                .get("primary_event_admission", {})
                .get("future"),
                "auxiliary_future_finance_excluded": report["telemetry_integrity"]
                .get("auxiliary_time_admission", {})
                .get("financial_transactions", {})
                .get("future"),
                "effect": report["effect_authorized"],
            }
        )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(
        json.dumps(evaluate(), indent=2, sort_keys=True, allow_nan=False) + "\n"
    )
