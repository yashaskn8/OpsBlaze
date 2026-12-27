"""Paired, read-only role admission and missingness replay; no outcome labels."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from backend.security_app_finance import FinancialTransactionObservation, analyze_financial_transactions


def replay(data: dict, arm: str) -> dict:
    if data.get("schema") != "opsblaze-paysim-finance-admission-v1" or len(data["records"]) != 5000:
        raise ValueError("wrong frozen input population")
    if ("time_precision_seconds" in FinancialTransactionObservation.model_fields) != (arm == "candidate"):
        raise ValueError("wrong source for declared arm")
    valid = []
    rejected = 0
    for row in data["records"]:
        wire = dict(row)
        if arm == "incumbent":
            # Legacy cannot represent timestamp resolution. Do not manufacture
            # missing session, principal, MFA, currency, reconciliation or sequence.
            wire.pop("time_precision_seconds")
        try:
            valid.append(FinancialTransactionObservation.model_validate_json(json.dumps(wire, allow_nan=False)))
        except ValueError:
            rejected += 1
    if arm == "incumbent" and valid:
        raise ValueError("legacy accepted a partial projection; manual representation review required")
    common = {"arm": arm, "unique_source_rows": len(data["records"]), "schema_admitted": len(valid),
              "schema_rejected": rejected, "scope": "intake and missingness only, no fraud labels"}
    if not valid:
        return {**common, "role_called": False, "representation": "unsupported_missing_attestations"}
    if rejected:
        raise ValueError("candidate projection lost publisher rows")
    results = []
    for copies in (1, 3):
        report, out = analyze_financial_transactions(
            tenant="paysim-public-simulation", investigation_id="inv-paysim-admission",
            transactions=valid * copies)
        if any(value is not False for value in (report["effect_authorized"], out.effect_authorized,
                                               report["can_transfer_funds"], report["can_modify_balances"],
                                               report["can_block_transactions"])):
            raise ValueError("unexpected financial authority")
        assessment_bytes = json.dumps(report["account_assessments"], sort_keys=True, separators=(",", ":")).encode()
        result = {
            "delivery_copies": copies, "received": report["transactions_received"],
            "unique_identities_inspected": report["transactions_evaluated"],
            "digest_valid_behavior_population": report["behavioral_transactions_evaluated"],
            "replays_collapsed": report["exact_duplicates_collapsed"],
            "quarantined": report["quarantined_deliveries"],
            "integrity_failures": len(report["integrity_failures"]),
            "unique_citation_refs": len(set(out.input_evidence_refs)),
            "citation_roster_sha256": hashlib.sha256(json.dumps(out.input_evidence_refs).encode()).hexdigest(),
            "account_count": len(report["account_assessments"]),
            "account_assessment_sha256": hashlib.sha256(assessment_bytes).hexdigest(),
            "suspicious_findings": sum(f["category"] == "suspicious_observation" for f in report["findings"]),
            "all_findings": len(report["findings"]), "integrity_and_amount_authority": False,
            "execution_status": out.execution_status, "assessment_state": report["assessment_state"],
            "confidence": out.confidence, "missing_information": list(out.missing_information),
            "amount_total_available": sum(a["total_amount"] is not None for a in report["account_assessments"]),
            "effect_authorized": False,
        }
        results.append(result)
    return {**common, "role_called": True, "representation": "complete_projection_with_explicit_unknowns",
            "actual_role_replays": results}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--arm", choices=("incumbent", "candidate"), required=True)
    args = parser.parse_args()
    if args.manifest.stat().st_size > 8_000_000:
        raise ValueError("projected input exceeds byte budget")
    payload = args.manifest.read_bytes()
    result = replay(json.loads(payload), args.arm)
    result["input_sha256"] = hashlib.sha256(payload).hexdigest()
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
