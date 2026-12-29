"""Local controlled exact-native publisher conflict witness. No real advisory data."""
from datetime import UTC, datetime
import json

from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.supply_chain_intel import SoftwareComponent, TrustedAdvisoryRecord, compute_advisory_digest

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def inputs():
    c = SoftwareComponent(tenant="scope", asset="service", ecosystem="pypi", package="Demo_Name",
                          version="1.4", artifact_sha256="a"*64, deployed_at=NOW)
    a = TrustedAdvisoryRecord(advisory_id="CVE-2025-99999", source_feed="osv", ecosystem="pypi",
                              package="demo-name", affected_versions=("1.4",), fixed_version="1.5",
                              severity_score=9., published_at=NOW, source_digest="b"*64)
    b = a.model_copy(update={"affected_versions": ("1.3",), "fixed_version": "1.4", "source_digest": "c"*64})
    return c, a, b


def raw(row):
    doc = row.model_dump(mode="json")
    doc["source_digest"] = compute_advisory_digest(doc)
    return doc


def invoke(component, advisories, raw_advisories=(), *, remediated=()):
    r = AgenticDefenseControlPlane().investigate_omega_x(
        tenant="scope", events=[], until=NOW, components=[component], advisories=list(advisories),
        raw_untrusted_advisories=list(raw_advisories), remediated_keys=set(remediated), freshness_report={"checked": True},
        budget=ExecutionBudget(max_steps=64, max_concurrency=1, deadline_seconds=60))
    exposure = r["exposure_management"]
    threat = r["threat_intelligence"]
    recovery = r["recovery_outcome_verification"]
    if (r["effect_authorized"] or r["promotion_eligible"] or recovery["effect_authorized"]
            or recovery["action_executed"] or r["executor_component"]["real_world_effect_authorized"]):
        raise ValueError("unexpected effect or response authority")
    return {
        "exposure_ids": sorted(x["advisory_id"] for x in exposure["findings"] if x["advisory_id"]),
        "threats": sorted((x["advisory_id"], x["advisory_support"]) for x in threat["matched_threats"]),
        "exp_complete": exposure["advisory_applicability_complete"],
        "remediation_statuses": sorted(x["remediation_status"] for x in exposure["findings"]),
        "verified_remediated_findings": exposure["verified_remediated_findings"],
        "unresolved_remediation_findings": exposure.get("unresolved_remediation_findings"),
        "remediation_verification_complete": exposure.get("remediation_verification_complete"),
        "exposure_reduction_ratio": exposure["exposure_reduction_ratio"],
        "threat_complete": threat["advisory_applicability_complete"],
        "exp_unresolved": exposure["unresolved_applicability"],
        "threat_unresolved": threat["unresolved_applicability"],
        "conflicts": exposure.get("conflicting_advisory_identities", []),
        "recommendations": sorted((x["action_type"], x["target_asset"]) for x in r["recommendations"]),
        "role_state": {k:r["execution_accounting"]["per_agent"][k]["status"]
                       for k in ("exposure_management", "threat_intelligence")},
        "verification": r["independent_verification"]["verdict"],
        "recovery_stage": recovery["lifecycle_stage"],
        "effect_authorized": r["effect_authorized"],
    }


def study():
    c,a,b=inputs()
    unrelated=b.model_copy(update={"advisory_id":"CVE-2025-99998","affected_versions":("1.4",)})
    other_package=b.model_copy(update={"package":"different-library"})
    equivalent=a.model_copy(update={"package":"Demo.Name","affected_versions":("1.4.0","1.4"),
                                    "fixed_version":"1.5.0","source_digest":"d"*64})
    receipt = {key:invoke(c, rows, hints) for key,rows,hints in (
        ("valid_affected",[a],[]), ("valid_corrected",[b],[]),
        ("duplicate_deliveries",[a,a],[]), ("equivalent_spellings",[a,equivalent],[]),
        ("conflicting_same_publisher_identity",[a,b],[]),
        ("conflicting_reverse",[b,a],[]),
        ("distinct_advisory_preserved",[a,b,unrelated],[]),
        ("same_id_other_package",[a,other_package],[]),
        ("raw_cannot_poison_admitted",[a],[raw(b)]),
        ("raw_cannot_restore_conflicted",[a,b],[raw(a)]),
        ("raw_only_hint",[],[raw(a)]),
    )}
    receipt["asserted_remediation_conflict"] = invoke(c,[a],remediated=((c.asset,a.advisory_id),))
    receipt["corrected_inventory_with_assertion"] = invoke(c,[b],remediated=((c.asset,b.advisory_id),))
    return receipt


if __name__ == "__main__":
    print(json.dumps(study(), sort_keys=True, indent=2, allow_nan=False))
