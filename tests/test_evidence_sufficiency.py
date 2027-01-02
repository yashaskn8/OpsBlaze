"""Read-only evidence accounting: legacy diagnosis and scope stay distinct."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import unittest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_admission import classify_evidence_records
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.evidence_sufficiency import describe_evidence_admission

NOW = datetime(2027,1,2,tzinfo=UTC)


def receipt(ident="id", kind="service_health", payload=None):
    return build_evidence_record(source_kind=kind,target_service="gateway",source_id="local-fixture",
        evidence_id=ident,observed_at=NOW,ingested_at=NOW,payload=payload or {"status":"HEALTHY"})


class AdmissionLedgerTests(unittest.TestCase):
    def test_all_disjoint_outcomes_conserve_input_and_conflicts(self):
        r=receipt()
        rows=[r, replace(r,evidence_id="stale",observed_at=NOW-timedelta(seconds=301)),
              replace(r,evidence_id="missing",availability="MISSING"),
              replace(r,evidence_id="unavailable",availability="UNAVAILABLE"),
              replace(r,evidence_id="corrupt",sha256="0"*64),
              replace(r,evidence_id="envelope",source_version=""),
              replace(r,evidence_id="conflict"),
              replace(r,evidence_id="conflict",source_id="other",sha256="0"*64),
              replace(r,evidence_id="")]
        out=describe_evidence_admission(classify_evidence_records(rows,NOW),separately_routed_request_trace_records=0)
        self.assertEqual(out["total_supplied_records"],9)
        self.assertEqual(out["admitted_fresh_records"],1)
        self.assertEqual(out["withheld_records"],8)
        self.assertEqual(out["conflicting_rows_also_corrupted"],1)
        self.assertEqual(out["exclusive_admission_counts"],{
            "ADMITTED_FRESH":1,"STALE":1,"MISSING":1,"UNAVAILABLE":1,"CORRUPTED":1,
            "INVALID_ENVELOPE":1,"CONFLICTING_IDENTITY":2,"INVALID_IDENTITY":1,"UNCLASSIFIED":0})
        self.assertEqual(sum(sum(c.values()) for c in out["by_source_kind"].values()),9)
        self.assertEqual(out["required_telemetry_coverage"],"NOT_ESTABLISHED_BY_ADMISSION_LEDGER")

    def test_invalid_source_kind_is_unscoped_not_missing_modality(self):
        row=replace(receipt(), source_kind=[])
        out=describe_evidence_admission(classify_evidence_records([row],NOW),separately_routed_request_trace_records=0)
        self.assertEqual(out["by_source_kind"],{"UNSCOPED":{"INVALID_ENVELOPE":1}})
        self.assertEqual(out["admission_state"],"NO_FRESH_ENVELOPE_ADMITTED")

    def test_empty_input_does_not_claim_complete_scope(self):
        out=describe_evidence_admission(classify_evidence_records([],NOW),separately_routed_request_trace_records=0)
        self.assertEqual(out["admission_state"],"NO_RECORDS_SUPPLIED")
        self.assertEqual(out["by_source_kind"],{})
        self.assertEqual(out["causal_certification"],"NOT_ESTABLISHED_BY_ADMISSION_LEDGER")

    def test_trace_only_accounting_is_not_a_certificate(self):
        span={"trace_id":"local-trace","span_id":"root","parent_span_id":None,"service":"gateway",
            "started_ns":0,"ended_ns":100_000_000,"status_code":200,"outcome":"success",
            "child_span_ids":[],"failed_dependency_span_ids":[],"contract_violations":0,"budget_ms":10}
        row=receipt("trace",kind="distributed_traces",payload={"spans":[span]})
        rep=analyze_operational_evidence([row],now=NOW)
        s=rep.evidence_summary
        self.assertEqual(s["fresh_valid"],0)
        self.assertEqual(s["request_origin_findings"]["status"],"COMPLETE_CAPTURE")
        ledger=s["evidence_admission_ledger"]
        self.assertEqual(ledger["admitted_fresh_records"],1)
        self.assertEqual(ledger["ordinary_analysis_fresh_records"],0)
        self.assertEqual(ledger["separately_routed_request_trace_records"],1)
        self.assertIsNone(s["request_origin_findings"]["causal_certificate"])
        self.assertFalse(s["request_origin_findings"]["auto_execute"])
        self.assertFalse(rep.recommendations)

    def test_duplicates_are_supplied_records_not_independent(self):
        r=receipt()
        out=describe_evidence_admission(classify_evidence_records([r,r],NOW),separately_routed_request_trace_records=0)
        self.assertEqual(out["admitted_fresh_records"],2)
        self.assertEqual(out["counting_unit"],"SUPPLIED_RECORDS_NOT_UNIQUE_OR_INDEPENDENT_OBSERVATIONS")
