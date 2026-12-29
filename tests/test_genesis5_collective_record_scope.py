"""Record-scoped negative evidence, two real domains and no authority escalation."""
from datetime import timedelta
import unittest

from backend.agentic_contracts import AgentOutput
from backend.collaborative_intelligence import EvidenceGraph, GraphEvidenceBinding
from scripts.genesis5_w3_scope_receipt import NOW, inputs, run, study

ROLE = "data_protection"
DETAIL = "policy_approved_backup_vault_access"


def output(role, *, observations=(), counter=()):
    return AgentOutput(agent_id=role, tenant="scope", investigation_id="scope-test",
        confidence=.6, recommended_next_step="Review records", execution_status="completed",
        audit_id="audit-scope", duration_ms=0., observations=observations, counterevidence=counter)


def counter(**updates):
    return {"asset":"service","detail":DETAIL,"scope":"access_record_only","citations":["approved"],**updates}


def graph(context=DETAIL):
    g=EvidenceGraph(tenant="scope", investigation_id="scope-test")
    g.bind_primary_evidence([
        GraphEvidenceBinding("approved","same","service","data",NOW,None,context),
        GraphEvidenceBinding("approved-alias","same","service","data",NOW,None,context),
        GraphEvidenceBinding("other","other","service","data",NOW),
        GraphEvidenceBinding("elsewhere","foreign","another","data",NOW,None,DETAIL),
    ])
    return g


def finding(ref):
    return {"asset":"service","category":"suspicious_observation","citations":[ref]}


def review(g):
    return g.review_assets(cutoff=NOW, freshness_status="FRESH",
                           role_statuses={ROLE:"completed","alert_triage":"completed"})["assets"][0]


class TestRecordScope(unittest.TestCase):
    def test_receipt_scoped_context_not_an_asset_wide_alibi(self):
        for reverse in (False,True):
            g=graph()
            outputs=(output(ROLE,counter=(counter(),)),output("alert_triage",observations=(finding("other"),)))
            for entry in outputs[::(-1 if reverse else 1)]:
                g.ingest_agent_output(entry)
            self.assertFalse([e for e in g.edges if e["relation"]=="contradicts"])
            self.assertFalse(g.detect_disagreements())
            item=review(g)
            self.assertEqual((item["outcome"],item["suspicious_records"],item["record_scoped_contexts"]),
                             ("suspicious_security_observation",1,1))
            self.assertEqual(item["unresolved_challenges"],0)

    def test_exact_same_record_alias_remains_a_real_contest(self):
        for reverse in (False,True):
            g=graph()
            outputs=(output(ROLE,counter=(counter(),)),output("alert_triage",observations=(finding("approved-alias"),)))
            for entry in outputs[::(-1 if reverse else 1)]:
                g.ingest_agent_output(entry)
            self.assertEqual(len([e for e in g.edges if e["relation"]=="contradicts"]),1)
            self.assertTrue(g.detect_disagreements())
            item=review(g)
            self.assertEqual(item["outcome"],"review_required")
            self.assertEqual(item["unresolved_challenges"],1)
            self.assertFalse(item["effect_authorized"])

    def test_unbound_ambiguous_malformed_scope_cannot_suppress_genuine_challenge(self):
        variants=((ROLE,counter(citations=["missing"]),DETAIL),
                  (ROLE,counter(citations=["elsewhere"]),DETAIL),
                  (ROLE,counter(citations=["approved","other"]),DETAIL),
                  (ROLE,counter(detail="policy_approved_internal_approved_access"),DETAIL),
                  (ROLE,counter(scope="unverified"),DETAIL),
                  ("alert_triage",counter(),DETAIL),
                  (ROLE,counter(),None))
        for role, claim, context in variants:
            with self.subTest(role=role,claim=claim,context=context):
                g=graph(context)
                g.ingest_agent_output(output(role,counter=(claim,)))
                g.ingest_agent_output(output("alert_triage",observations=(finding("other"),)))
                self.assertTrue(g.detect_disagreements())
                self.assertEqual(review(g)["outcome"],"review_required")
                self.assertEqual(review(g)["record_scoped_contexts"],0)

    def test_conflicting_alias_semantics_do_not_attest_scope(self):
        g=EvidenceGraph(tenant="scope",investigation_id="scope-test")
        g.bind_primary_evidence([
            GraphEvidenceBinding("approved","same","service","data",NOW,None,DETAIL),
            GraphEvidenceBinding("alias","same","service","data",NOW,None,None),
            GraphEvidenceBinding("other","other","service","data",NOW),
        ])
        g.ingest_agent_output(output(ROLE,counter=(counter(),)))
        g.ingest_agent_output(output("alert_triage",observations=(finding("other"),)))
        self.assertNotIn("approved",g.primary_bindings())
        self.assertEqual(review(g)["outcome"],"review_required")

    def test_stale_context_does_not_resolve_or_corroborate_a_claim(self):
        old = NOW - timedelta(minutes=6)
        g=EvidenceGraph(tenant="scope", investigation_id="scope-test")
        g.bind_primary_evidence([
            GraphEvidenceBinding("approved","same","service","data",old,None,DETAIL),
            GraphEvidenceBinding("other","other","service","data",NOW),
        ])
        g.ingest_agent_output(output(ROLE,counter=(counter(),)))
        g.ingest_agent_output(output("alert_triage",observations=(finding("approved"),)))
        item=review(g)
        self.assertEqual(item["outcome"],"review_required")
        self.assertEqual(item["suspicious_records"],0)
        self.assertEqual(item["record_scoped_contexts"],0)
        self.assertEqual(item["gaps"]["outside_review_window"],1)

    def test_cross_tenant_scoped_counter_cannot_enter_graph_or_native_investigation(self):
        g=graph()
        claim=output(ROLE,counter=(counter(),)).model_copy(update={"tenant":"foreign"})
        with self.assertRaises(PermissionError):
            g.ingest_agent_output(claim)
        _,approved,_=inputs()
        with self.assertRaises(PermissionError):
            run([approved.model_copy(update={"tenant":"foreign"})])

    def test_native_unrelated_access_never_cancels_supported_record_and_domains_ablate(self):
        receipt=study()
        self.assertEqual(receipt["suspicious_only"]["assets"]["service"]["records"],1)
        self.assertEqual(receipt["approved_only"]["assets"]["service"]["outcome"],"insufficient_evidence")
        mixed=receipt["same_asset_independent_access"]
        self.assertEqual(mixed["assets"]["service"]["outcome"],"suspicious_security_observation")
        self.assertEqual(mixed["assets"]["service"]["record_scoped_contexts"],1)
        self.assertEqual(mixed["assets"]["service"]["challenges"],0)
        self.assertEqual(mixed["recommendation_types"],receipt["suspicious_only"]["recommendation_types"])
        self.assertEqual(mixed["verification"],receipt["suspicious_only"]["verification"])
        full=receipt["mixed_domains_full"]["assets"]["service"]
        self.assertEqual(full["records"],3)
        self.assertEqual(full["modalities"],["data","endpoint"])
        self.assertEqual(full,receipt["mixed_domains_shuffled"]["assets"]["service"])
        self.assertEqual(receipt["mixed_domains_dlp_skipped"]["assets"]["service"]["records"],2)
        self.assertEqual(receipt["mixed_domains_endpoint_skipped"]["assets"]["service"]["records"],1)
        self.assertEqual(receipt["mixed_domains_core12"]["assets"]["service"]["records"],2)
        self.assertFalse(receipt["mixed_domains_both_skipped"]["assets"])
        self.assertEqual(receipt["missing_freshness"]["assets"]["service"]["outcome"],"unknown")
        self.assertGreater(receipt["real_endpoint_challenge"]["assets"]["service"]["challenges"],0)
        self.assertEqual(receipt["real_endpoint_challenge"]["assets"]["service"]["outcome"],"review_required")
        self.assertFalse(receipt["ambiguous_access_receipt"]["assets"])
        self.assertTrue(all(not r["effect_authorized"] and not r["promotion_eligible"] for r in receipt.values()))
        for name, report in receipt.items():
            if name != "mixed_domains_core12":
                self.assertEqual(report["recovery"]["lifecycle_stage"],"NO_ACTION_EXECUTED")
                self.assertFalse(report["recovery"]["incident_closure_eligible"])
                self.assertFalse(report["executor"]["real_world_effect_authorized"])
