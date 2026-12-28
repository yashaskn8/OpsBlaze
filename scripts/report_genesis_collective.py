"""Report actual role/ablation observations without opening held truths."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import median

from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
from scripts.qualify_genesis_collective import GROUPS

# Input / algorithm, output boundary, and what this cohort can actually exercise.
ROLE_SCOPE = {
    "threat_intelligence":("detection", "Trusted package advisory/version applicability and exposure observations (shared with exposure management)", "No SBOM/advisory source in these windows."),
    "telemetry_integrity":("governance", "Checks collector freshness, source health and untrusted envelopes", "Integrity warnings are not operational fault labels; original enrolled collector roster unavailable."),
    "alert_triage":("detection", "Groups raw service-failure records and inherited domain findings by asset, scoped citations, preserves conflicts", "Does not infer operational impact from ordinary shared records or most neutral continuous KPIs."),
    "network_intelligence":("detection", "Measured flow loss/latency plus robust historical deviation of bytes and connections", "A service span duration is not a packet-flow receipt; no network exporter here."),
    "identity_intelligence":("detection", "Scoped identity/authentication sequences and privilege signals", "No authentication lifecycle records; no implicit evidence from absence."),
    "endpoint_intelligence":("detection", "Groups emitter-supported endpoint alerts/process/file signals", "No endpoint security observations."),
    "exposure_management":("detection", "Matches trusted advisories and integrity/Remediation evidence to package inventories", "Shares advisory provenance with role 01; no independent endpoint telemetry here."),
    "rca_investigation":("causal", "Ranks local dependencies and source-bound multimodal operational observations; abstains on ambiguity", "No inferred ground-truth topology supplied. Fault-presence labels cannot validate root localization."),
    "incident_correlation":("corroboration", "Temporal grouping of related asset observations and source-bound domain findings", "A group is not a diagnosis; individual indicator requires an explicit failed cited event."),
    "predictive_intelligence":("predictive", "Calendar-slot rolling-origin local error/forecast comparison versus persistence", "One minute does not supply historical forecast support; no forecasting labels."),
    "response_recommendation":("governance", "Evidence- and policy-bounded read-only action recommendations", "No detection credit for producing or suppressing a recommendation."),
    "independent_verification":("verification", "Checks admitted primary bindings, citations, policy and authenticated handoff", "Veracity of evidence does not label an operational incident."),
    "application_api_security":("detection", "Typed HTTP observations, authorization, session and principal evidence", "Some traces carry status, but mandatory identity/session/decision and method not available; not fabricated."),
    "cloud_security":("detection", "Cloud/Kubernetes policy/config change comparison against supplied baseline", "Kubernetes resource measurement is not a policy or configuration receipt."),
    "data_protection":("detection", "Typed export/access observations with authorization and destination context", "No DLP input in source measurements."),
    "financial_transaction_intelligence":("detection", "Bounded ledger evidence/transaction reconciliation, currency and session checks", "No transactions; asset service names do not manufacture this evidence."),
    "adversarial_verification":("verification", "Tests existing evidence conclusions for unsupported assumptions and contradictions", "Challenge is not a separate observation."),
    "business_impact_intelligence":("prioritization", "Scores evidenced findings with declared asset significance and context", "No independent business-impact gold or criticality records."),
    "recovery_outcome_verification":("verification", "Compares requested action, isolated receipt and recovery evidence", "No executor was invoked; no action or verified recovery can follow."),
}


def main():
    p = argparse.ArgumentParser()
    for arg in ("projections","native","out","blind_ablations"):
        p.add_argument(arg,type=Path)
    a = p.parse_args()
    cohort = [json.loads(f.read_bytes()) for f in sorted(a.projections.glob("*.json"))]
    cohort = [r for r in cohort if r["split"]=="held"]
    if len(cohort) != 36:
        raise ValueError("required full roster: 36 windows, eighteen matched cases")
    names = [r["window_id"] for r in cohort]
    nat = [json.loads((a.native/(i+".json")).read_bytes()) for i in names]
    interventions = [json.loads((a.native/(i+"-ablate.json")).read_bytes()) for i in names]
    ext = [r["results"]["extended"] for r in nat]
    abs_ = [r["results"] for r in interventions]
    if len({j["window_id"] for j in interventions})!=36:
        raise ValueError("duplicate receipt")
    roles = {}
    for k,contract in sorted(ALL_ANALYTICAL_AGENT_CONTRACTS.items(), key=lambda kv:kv[1].agent_number):
        scope = ROLE_SCOPE[k]
        roles[k] = {"number":contract.agent_number,"responsibility":scope[0],"algorithm_and_input":scope[1],"limits":scope[2],
                    "actual_extended_status":dict(Counter(r["status"][k] for r in ext)),
                    "only_role_status":dict(Counter(r[f"only:{k}"]["status"] for r in abs_)),
                    "solo_op_alerts":sum(r[f"only:{k}"]["alert"] is True for r in abs_),
                    "solo_op_answered":sum(r[f"only:{k}"]["alert"] is not None for r in abs_),
                    "removed_changes_full_triage":sum(r[f"minus:{k}"]!=e["triage"] for r,e in zip(abs_,ext,strict=True)),
                    "median_extended_ms":median(e["role_ms"][k] for e in ext),
                    "confidence_scope":"Native role heuristics are not calibrated probabilities of fault presence. No assignment of detection credit to governance.",
                    "can_mutate":contract.can_mutate}
    groups = {g:sum(r[f"group:{g}"]!=e["triage"] for r,e in zip(abs_,ext,strict=True)) for g in GROUPS}
    modes = {f:sum(r[f"modality:{f}"]!=e["triage"] for r,e in zip(abs_,ext,strict=True)) for f in ("logs","metrics","traces")}
    report={"truth_source":"held by separate steward; this audit reads none of it","held_windows":36,"matched_cases":18,
            "native_investigations":(2+44)*36,"only_role_arms":19,"leave_one_role_out_arms":19,"group_removal_arms":3,"modality_removal_arms":3,
            "aggregate_cpu_seconds":sum(r["cpu_seconds"] for r in nat+interventions),
            "observations":{f:{k:sum(r["tally"][f][k] for r in cohort) for k in ("raw","projectable","used")} for f in ("logs","metrics","traces")},
            "role_audit":roles,"group_changes_full_triage":groups,"modality_changes_full_triage":modes,
            "individual_true_calls_are_not_evidence_of_positive_marginal_contribution":True,
            "confirmed_security_claims":sum(r["confirmed_security"] for r in ext),
            "suspicions_not_treated_as_fault_or_compromise":sum(r["unsupported_security_side_alerts"] for r in ext),
            "graph_chosen_unknown_or_nonanswer":sum(r["graph_unknown"] for r in ext),
            "graph_citation_role_mentions":sum(r["citing_roles_counted"] for r in ext),
            "graph_unique_primary_records":sum(r["unique_cited_records"] for r in ext),
            "effect_authorized":False,"component_19":"isolated and never invoked; not an analytical detector",
            "no_runtime_promotion":True}
    a.out.write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    pred=[]
    for i,row in zip(names,abs_,strict=True):
        out = {}
        for k,v in row.items():
            if isinstance(v,dict):
                out[k]=None if v["alert"] is None else int(v["alert"])
            else:
                out[k]=v
        pred.append({"window_id":i,"split":"held","scores":out})
    a.blind_ablations.write_text(json.dumps({"predictions":pred},sort_keys=True,allow_nan=False))


if __name__ == "__main__":
    main()
