"""Typed publisher record conflict controls; no live infrastructure or external effects."""
import unittest

from backend.supply_chain_intel import (
    admit_trusted_advisories, correlate_exposures, exposure_claim_supported, exposure_source_ref,
)
from scripts.genesis5_w3_advisory_receipt import inputs, study


class TestPublisherIdentity(unittest.TestCase):
    def test_conflicting_identity_is_not_a_patch_review_and_other_id_remains(self):
        rows=study()
        for k in ("valid_affected","duplicate_deliveries","equivalent_spellings","same_id_other_package","raw_cannot_poison_admitted"):
            with self.subTest(case=k):
                self.assertEqual(rows[k]["exposure_ids"],["CVE-2025-99999"])
                self.assertTrue(rows[k]["recommendations"])
        self.assertFalse(rows["valid_corrected"]["recommendations"])
        for k in ("conflicting_same_publisher_identity","conflicting_reverse","raw_cannot_restore_conflicted"):
            with self.subTest(case=k):
                info=rows[k]
                self.assertFalse(info["exposure_ids"])
                self.assertFalse(info["recommendations"])
                self.assertFalse(info["threats"])
                self.assertFalse(info["exp_complete"])
                self.assertFalse(info["threat_complete"])
                self.assertTrue(info["exp_unresolved"] and info["threat_unresolved"])
                self.assertEqual(info["role_state"],{"exposure_management":"abstained","threat_intelligence":"abstained"})
        self.assertEqual(rows["conflicting_same_publisher_identity"],rows["conflicting_reverse"])
        self.assertEqual(rows["distinct_advisory_preserved"]["exposure_ids"],["CVE-2025-99998"])
        self.assertTrue(rows["distinct_advisory_preserved"]["recommendations"])
        self.assertFalse(rows["raw_only_hint"]["recommendations"])
        self.assertEqual(rows["raw_only_hint"]["threats"],[("CVE-2025-99999","raw_schema_and_self_digest_only")])
        self.assertTrue(all(not v["effect_authorized"] for v in rows.values()))

    def test_verifier_rejects_cited_favorable_half_of_conflicting_roster(self):
        c,a,b=inputs()
        obs,=correlate_exposures(tenant="scope",components=[c],advisories=[a])["findings"]
        sources={exposure_source_ref(r):r for r in (c,a)}
        self.assertTrue(exposure_claim_supported(obs,tuple(obs["citations"]),sources,"scope"))
        self.assertFalse(exposure_claim_supported(obs,tuple(obs["citations"]),
            {**sources,exposure_source_ref(b):b},"scope"))
        # Wrong-key object is not a digest-bound primary disagreement.
        self.assertTrue(exposure_claim_supported(obs,tuple(obs["citations"]),{**sources,"wrong":b},"scope"))
        self.assertFalse(exposure_claim_supported(obs,tuple(obs["citations"]),sources,"foreign"))

    def test_asserted_remediation_does_not_override_current_affected_inventory(self):
        c,a,_=inputs()
        report=correlate_exposures(tenant="scope",components=[c],advisories=[a],remediated_keys={(c.asset,a.advisory_id)})
        obs,=report["findings"]
        self.assertEqual(obs["remediation_status"],"verification_required")
        self.assertEqual(report["verified_remediated_findings"],0)
        self.assertEqual(report["unresolved_remediation_findings"],1)
        self.assertEqual(report["exposure_reduction_ratio"],0)
        self.assertFalse(report["remediation_verification_complete"])
        # Existing independent patch-review denial still applies; conflicting
        # current inventory cannot itself grant execution or new recommendation.
        sources={exposure_source_ref(r):r for r in (c,a)}
        self.assertFalse(exposure_claim_supported({**obs,"remediation_status":"open"},
            tuple(obs["citations"]),sources,"scope",{(c.asset,a.advisory_id)}))
        receipt=study()
        r=receipt["asserted_remediation_conflict"]
        self.assertFalse(r["recommendations"])
        self.assertEqual(r["role_state"]["exposure_management"],"abstained")
        self.assertEqual(r["verified_remediated_findings"],0)
        self.assertEqual(r["exposure_reduction_ratio"],0)
        self.assertTrue(r["threats"])
        self.assertFalse(r["effect_authorized"])
        fixed=receipt["corrected_inventory_with_assertion"]
        self.assertFalse(fixed["exposure_ids"])
        self.assertEqual(fixed["verified_remediated_findings"],0)

    def test_admitted_semantic_duplicates_not_false_conflicts(self):
        _,a,b=inputs()
        alias=a.model_copy(update={"package":"Demo.Name","affected_versions":("1.4.0","1.4"),
                                  "fixed_version":"1.5.0","source_digest":"d"*64})
        accepted,conflicts=admit_trusted_advisories([a,alias,a])
        self.assertEqual(len(accepted),1)
        self.assertFalse(conflicts)
        self.assertEqual(admit_trusted_advisories([alias,a]),(accepted,conflicts))
        self.assertTrue(admit_trusted_advisories([a,b])[1])
