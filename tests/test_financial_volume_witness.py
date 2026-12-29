"""Actual Agent16 monetary completeness and legitimate bounded witnesses."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import unittest

from backend.agentic_defense import AgenticDefenseControlPlane
from backend.evaluation.banking_reference_env import build_banking_qualification_fixtures
from backend.security_app_finance import (FinancialTransactionObservation, analyze_financial_transactions,
                                          compute_transaction_integrity_digest, transaction_ref)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def observation(i, value, *, documented="none", peer="p", mfa=True, when=None):
    raw = dict(
        txn_id=f"t{i}", tenant="w5", account_hash="a", counterparty_hash=peer,
        session_id="s", principal_hash="u", amount=float(value), currency="USD",
        channel="api", txn_type="transfer", mfa_verified=mfa, documented_exception=documented,
        expected_ledger_delta=-float(value), observed_ledger_delta=-float(value), sequence_no=i+1,
        observed_at=when if when is not None else NOW-timedelta(minutes=4)+timedelta(seconds=i),
    )
    return FinancialTransactionObservation(**raw, integrity_sha256=compute_transaction_integrity_digest(raw))


def role(rows):
    return analyze_financial_transactions(tenant="w5", investigation_id="finance-volume", transactions=rows)


def witnesses(rows, out):
    lookup = {transaction_ref(r): r for r in rows}
    cited = next((c["citations"] for c in out.counterevidence
                  if c["detail"] == "documented_legitimate_activity_with_mfa_and_reconciliation"), [])
    return [lookup[ref] for ref in cited]


class TestFinancialUnusualVolume(unittest.TestCase):
    def test_unqualified_monetary_lane_reaches_full_native_runtime(self):
        rows = [observation(0, 30000), observation(1, 30000)]
        result = AgenticDefenseControlPlane().investigate_omega_x(
            tenant="w5", events=[], financial_transactions=rows, until=NOW)
        agent = result["agent_outputs"]["financial_transaction_intelligence"]
        finance = result["financial_transaction_intelligence"]
        self.assertEqual(agent["execution_status"], "abstained")
        self.assertEqual(agent["confidence"], 0.)
        self.assertIn("activity_baseline_or_complete_corroboration_absent", agent["missing_information"])
        self.assertFalse(finance["findings"])
        self.assertFalse(finance["legitimate_unusual_preserved"])
        self.assertFalse(finance["can_block_transactions"])
        self.assertFalse(finance["can_transfer_funds"])
        self.assertFalse(finance["can_modify_balances"])
        self.assertFalse(result["effect_authorized"])

    def test_amount_qualified_citations_cannot_omit_actual_large_row(self):
        rows = [observation(i, 1, documented="scheduled_payroll") for i in range(26)]
        rows.append(observation(26, 50000, documented="scheduled_payroll"))
        result, out = role(rows)
        cited = witnesses(rows, out)
        self.assertEqual(result["legitimate_unusual_preserved"], ["a"])
        self.assertLessEqual(len(cited), 25)
        self.assertGreaterEqual(sum(Decimal(str(r.amount)) for r in cited), Decimal(50000))
        self.assertTrue(any(r.txn_id == "t26" for r in cited))
        self.assertFalse(result["findings"])

    def test_count_qualified_citations_prove_actual_four_peers_and_six_rows(self):
        rows = [observation(i, 1, documented="scheduled_payroll") for i in range(25)]
        rows.extend(observation(i, 1, peer=f"p{i}", documented="scheduled_payroll") for i in range(25, 28))
        result, out = role(rows)
        cited = witnesses(rows, out)
        self.assertEqual(result["legitimate_unusual_preserved"], ["a"])
        self.assertGreaterEqual(len(cited), 6)
        self.assertGreaterEqual(len({r.counterparty_hash for r in cited}), 4)
        self.assertLessEqual(len(cited), 25)
        self.assertFalse(result["findings"])

    def test_failed_bounded_proof_abstains_and_later_qualifying_witness_recovers(self):
        rows = [observation(i, 1950, documented="scheduled_payroll") for i in range(26)]
        result, out = role(rows)
        self.assertFalse(witnesses(rows, out))
        self.assertFalse(result["legitimate_unusual_preserved"])
        self.assertEqual(out.execution_status, "abstained")
        self.assertIn("activity_baseline_or_complete_corroboration_absent", out.missing_information)
        later = [*rows, observation(26, 4000, documented="scheduled_payroll")]
        result, out = role(later)
        cited = witnesses(later, out)
        self.assertEqual(result["legitimate_unusual_preserved"], ["a"])
        self.assertGreaterEqual(sum(Decimal(str(r.amount)) for r in cited), Decimal(50000))
        self.assertLessEqual(len(cited), 25)
        self.assertFalse(result["findings"])
        self.assertIn("activity_baseline_or_complete_corroboration_absent", out.missing_information)
        # Expired receipts cannot rescue a later qualifying window.
        shifted = [*rows, observation(26, 30000, documented="scheduled_payroll", when=NOW+timedelta(minutes=2)),
                   observation(27, 20000, documented="scheduled_payroll", when=NOW+timedelta(minutes=2, seconds=2))]
        result, out = role(shifted)
        self.assertEqual({r.txn_id for r in witnesses(shifted, out)}, {"t26", "t27"})

    def test_original_denied_mfa_proof_and_banking_cases_retained(self):
        rows = [observation(i, 1000, mfa=False if i == 0 else True) for i in range(24)]
        rows += [observation(24, 50000)]
        result, _ = role(rows)
        finding, = [x for x in result["findings"] if "abnormal_transaction_velocity" in x["signals"]]
        refs = finding["signal_evidence_refs"]["abnormal_transaction_velocity"]
        picked = [r for r in rows if transaction_ref(r) in refs]
        self.assertLessEqual(len(picked), 25)
        self.assertTrue(any(r.mfa_verified is False for r in picked))
        self.assertGreaterEqual(sum(Decimal(str(r.amount)) for r in picked), Decimal(50000))
        fixtures = build_banking_qualification_fixtures(tenant="w5", until=NOW)
        relevant = [f for f in fixtures if f.financial_transactions]
        self.assertEqual(len(relevant), 3)
        for fixture in relevant:
            payload, _ = role(fixture.financial_transactions)
            if fixture.family == "transaction_anomaly":
                self.assertTrue(any(r["category"] == "suspicious_observation" for r in payload["findings"]))
            elif fixture.family == "legitimate_unusual_activity":
                self.assertEqual(payload["legitimate_unusual_preserved"], ["acct-corp-payroll"])
                self.assertFalse(payload["findings"])
            else:
                self.assertFalse(payload["findings"])
            self.assertFalse(payload["effect_authorized"])
