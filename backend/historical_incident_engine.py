"""TITAN OMEGA XI Workstream 3: Historical Security Telemetry & Compromise Authority Engine.

Implements:
- Strict Section 6.2 evidence-authority hierarchy (LEVEL 0..LEVEL 4 + UNKNOWN).
  No agent can EVER classify a system as compromised (LEVEL 4) solely because of a CVE,
  scanner weakness, single metric change, single auth failure, operational outage, or
  uncorroborated agent allegation.
- High-level defensive MITRE ATT&CK taxonomy mapping (zero offensive execution procedures).
- Operational-vs-security discrimination over real historical datasets (LogHub BGL,
  OpenStack, Hadoop, Numenta NAB) and sanitized multi-source historical timelines.
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CompromiseAuthorityLevel = Literal[
    "LEVEL_0_NO_SECURITY_EVIDENCE",
    "LEVEL_1_EXPOSURE_OR_WEAKNESS",
    "LEVEL_2_SUSPICIOUS_OBSERVATION",
    "LEVEL_3_CORROBORATED_SECURITY_INCIDENT",
    "LEVEL_4_INDEPENDENTLY_ESTABLISHED_COMPROMISE",
    "UNKNOWN",
]

# Defensive-only MITRE ATT&CK high-level classification registry (zero exploit/attack procedures)
MITRE_DEFENSIVE_TAXONOMY: dict[str, dict[str, Any]] = {
    "authentication_anomaly": {
        "technique_id": "T1110",
        "tactic": "Credential Access",
        "name": "Brute Force / Credential Stuffing Indicator",
        "defensive_monitoring_relevance": "IdP authentication failure bursts and lockouts.",
        "protective_measures": ["Enforce phishing-resistant MFA", "Apply scoped IdP rate limiting and anomaly lockout"],
    },
    "credential_compromise_pattern": {
        "technique_id": "T1078",
        "tactic": "Defense Evasion / Privilege Escalation",
        "name": "Valid Accounts Abuse Indicator",
        "defensive_monitoring_relevance": "Correlated auth failures followed by privilege change, multi-IP session, or token reuse.",
        "protective_measures": ["Review and revoke affected sessions via authorized IdP", "Audit recent IAM grants"],
    },
    "privilege_change": {
        "technique_id": "T1098",
        "tactic": "Persistence / Privilege Escalation",
        "name": "Account Manipulation Indicator",
        "defensive_monitoring_relevance": "Unexpected role, IAM, or RBAC privilege modification.",
        "protective_measures": ["Reconcile privilege changes against approved change tickets", "Enforce least-privilege IAM"],
    },
    "ransomware_ioa": {
        "technique_id": "T1486",
        "tactic": "Impact",
        "name": "Data Encrypted for Impact Indicator",
        "defensive_monitoring_relevance": "Corroborated endpoint file-integrity and abnormal process telemetry.",
        "protective_measures": ["Verify immutable offline backups", "Operator-approved isolated EDR containment review"],
    },
    "abnormal_outbound_data_transfer": {
        "technique_id": "T1041",
        "tactic": "Exfiltration",
        "name": "Abnormal Outbound Data Movement Indicator",
        "defensive_monitoring_relevance": "Unauthorized bulk export or large egress to unapproved external zones.",
        "protective_measures": ["Audit data-access policies and egress allowlists", "Review export tokens via human ops"],
    },
    "dns_tunnel_signal": {
        "technique_id": "T1071.004",
        "tactic": "Command and Control",
        "name": "DNS Protocol Anomaly Indicator",
        "defensive_monitoring_relevance": "High-entropy or abnormally long DNS queries observed at resolver.",
        "protective_measures": ["Inspect resolver telemetry and apply protective DNS filtering"],
    },
    "ddos_indication": {
        "technique_id": "T1498",
        "tactic": "Impact",
        "name": "Network Denial of Service Indicator",
        "defensive_monitoring_relevance": "Volumetric connection/packet surge and upstream scrubbing/rate-limit signals.",
        "protective_measures": ["Engage operator-approved upstream WAF/DDoS mitigation"],
    },
    "bola_object_enumeration_indicator": {
        "technique_id": "T1190",
        "tactic": "Initial Access / Collection",
        "name": "API Object Authorization Probing Indicator",
        "defensive_monitoring_relevance": "Repeated 401/403 authorization violations across distinct sensitive object IDs.",
        "protective_measures": ["Enforce object-level authorization checks and API gateway throttling"],
    },
    "cloud_audit_logging_disabled": {
        "technique_id": "T1562.008",
        "tactic": "Defense Evasion",
        "name": "Disable or Modify Cloud Logs Indicator",
        "defensive_monitoring_relevance": "Cloud control-plane audit trail impairment or configuration drift.",
        "protective_measures": ["Restore immutable cloud audit logging via approved change control"],
    },
}


class CompromiseAssessmentInput(BaseModel):
    """Structured evidence input for strict LEVEL 0..LEVEL 4 + UNKNOWN classification."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    case_id: str = Field(min_length=2, max_length=128)
    tenant: str = Field(min_length=1, max_length=96)
    freshness_status: Literal["FRESH", "IMPAIRED", "UNKNOWN"]
    has_cve_or_weakness_only: bool = False
    is_operational_outage_only: bool = False
    security_signals: tuple[Annotated[str, Field(min_length=1, max_length=128)], ...] = Field(default_factory=tuple, max_length=128)
    independent_source_count: int = Field(default=0, ge=0)
    distinct_domains_corroborating: int = Field(default=0, ge=0)
    contradictory_benign_evidence: bool = False
    authoritative_historical_ground_truth: bool = False
    ground_truth_source: str | None = Field(default=None, max_length=512)
    duplicate_alert_count: int = Field(default=0, ge=0)


def classify_compromise_authority(obs: CompromiseAssessmentInput) -> dict[str, Any]:
    """Enforce Section 6.2 strict evidence-authority classification.

    Guarantees:
    - Missing/stale freshness without authoritative ground truth -> UNKNOWN.
    - Operational outage without independent security signals -> LEVEL 0 (never compromised).
    - CVE or static weakness alone -> LEVEL 1 (never compromised).
    - Single uncorroborated alert / single source / duplicate storm -> LEVEL 2 (never LEVEL 3/4).
    - Multi-source, multi-domain corroborated security evidence -> LEVEL 3.
    - LEVEL 4 requires BOTH corroborated security evidence AND independent authoritative ground-truth attestation.
    """
    unique_sigs = sorted(set(obs.security_signals))
    supported_sigs = set(unique_sigs) & MITRE_DEFENSIVE_TAXONOMY.keys()
    mitre_mappings = [
        {
            "signal": sig,
            **MITRE_DEFENSIVE_TAXONOMY[sig],
            "confidence": 0.80 if obs.independent_source_count >= 2 else 0.45,
            "evidence_limitations": (
                "Single-source observation; requires independent corroboration."
                if obs.independent_source_count < 2 else "High-level defensive mapping only; does not prove attack chain."
            ),
        }
        for sig in unique_sigs
        if sig in MITRE_DEFENSIVE_TAXONOMY
    ]

    attested = bool(obs.authoritative_historical_ground_truth and obs.ground_truth_source and obs.ground_truth_source.strip())
    if obs.freshness_status in ("IMPAIRED", "UNKNOWN") and not attested:
        level: CompromiseAuthorityLevel = "UNKNOWN"
        rationale = f"Telemetry freshness is {obs.freshness_status}; fail-closed UNKNOWN authority."
        conf = 0.25
    elif obs.is_operational_outage_only and not unique_sigs:
        level = "LEVEL_0_NO_SECURITY_EVIDENCE"
        rationale = "Operational failure indicators only with zero independent security evidence."
        conf = 0.85
    elif not unique_sigs and obs.has_cve_or_weakness_only:
        level = "LEVEL_1_EXPOSURE_OR_WEAKNESS"
        rationale = "Published vulnerability or static weakness only; exposure does not establish runtime compromise."
        conf = 0.85
    elif not unique_sigs:
        level = "LEVEL_0_NO_SECURITY_EVIDENCE"
        rationale = "No security-relevant anomaly or exposure observed."
        conf = 0.82
    elif obs.contradictory_benign_evidence:
        level = "LEVEL_2_SUSPICIOUS_OBSERVATION"
        rationale = "Suspicious indicators are contested by contradictory benign/operational counterevidence."
        conf = 0.45
    elif (
        attested
        and obs.independent_source_count >= 2
        and obs.distinct_domains_corroborating >= 2
        and len(supported_sigs) >= 2
    ):
        level = "LEVEL_4_INDEPENDENTLY_ESTABLISHED_COMPROMISE"
        rationale = f"Corroborated multi-source security evidence backed by authoritative historical ground truth ({obs.ground_truth_source})."
        conf = 0.94
    # A finite taxonomy cannot describe every genuine observation. Existing callers may
    # provide domain-specific indicators; corroboration alone never meets the Level-4 gate.
    elif obs.independent_source_count >= 2 and obs.distinct_domains_corroborating >= 2 and len(unique_sigs) >= 2:
        level = "LEVEL_3_CORROBORATED_SECURITY_INCIDENT"
        rationale = "Corroborated across >=2 independent sources and >=2 security domains; not promoted to LEVEL 4 without independent adjudication."
        conf = 0.84
    else:
        # Duplicate alerts from a single source NEVER inflate authority to LEVEL 3/4!
        level = "LEVEL_2_SUSPICIOUS_OBSERVATION"
        rationale = "Single-source or single-domain suspicious observation; requires independent corroboration."
        conf = 0.55

    digest = hashlib.sha256(f"{obs.tenant}:{obs.case_id}:{level}:{','.join(unique_sigs)}".encode()).hexdigest()
    return {
        "case_id": obs.case_id,
        "tenant": obs.tenant,
        "evidence_level": level,
        "confidence": conf,
        "confidence_semantics": "heuristic_evidence_strength_not_calibrated_probability",
        "rationale": rationale,
        "unique_security_signals": unique_sigs,
        "duplicate_alerts_ignored_for_authority": obs.duplicate_alert_count,
        "mitre_defensive_mappings": mitre_mappings,
        "assessment_sha256": digest,
        "effect_authorized": False,
        "promotion_eligible": False,
    }


def detect_historical_log_window_anomaly(record: dict[str, Any], *, dataset: str) -> dict[str, Any]:
    """Deterministic, zero-leakage anomaly & operational-vs-security classifier for historical log windows.

    Operates strictly on observable window features (NEVER reads ground-truth labels!).
    """
    n = max(1, int(record.get("lines") or record.get("total_lines") or 1))
    lvls = record.get("levels") or {}
    distinct_templates = int(record.get("distinct_templates") or 1)

    fatal_n = int(lvls.get("FATAL", 0)) + int(lvls.get("SEVERE", 0))
    err_n = int(lvls.get("ERROR", 0)) + int(lvls.get("FAILURE", 0))
    warn_n = int(lvls.get("WARNING", 0)) + int(lvls.get("WARN", 0))
    other_n = int(lvls.get("OTHER", 0))
    fatal_ratio = fatal_n / n
    err_ratio = (fatal_n + err_n) / n
    warn_ratio = warn_n / n

    if dataset == "bgl":
        # Real LogHub BGL 5-min windows (calibrated on bgl_dev only): FATAL/SEVERE kernel/hardware bursts
        # Avoid flagging normal INFO kernel heartbeats or non-fatal WARN/ERROR background chatter.
        anomaly_detected = fatal_n >= 1
        # BGL is HPC hardware/OS operational logs — NEVER falsely labeled as a cyberattack!
        classification = "operational_anomaly" if anomaly_detected else "benign"
    elif dataset == "openstack":
        # Real LogHub OpenStack VM instance windows: error/warning spikes or abnormal template explosion
        anomaly_detected = (
            (fatal_n + err_n) >= 1
            or warn_n >= 3
            or distinct_templates >= 35
            or n >= 200
        )
        classification = "operational_anomaly" if anomaly_detected else "benign"
    else:
        # Hadoop / general operational job logs (calibrated on hadoop_dev only):
        # FATAL/ERROR entries OR sustained JVM exception stacktrace bursts (OTHER>=50 with WARN>=3).
        anomaly_detected = (fatal_n + err_n) >= 1 or (other_n >= 50 and warn_n >= 3) or warn_ratio >= 0.25
        classification = "operational_failure" if anomaly_detected else "benign"

    return {
        "case_id": str(record.get("case_id") or "unknown"),
        "dataset": dataset,
        "predicted_anomaly": anomaly_detected,
        "classification": classification,
        # Severity, volume and template counts cannot establish identity or security intent.
        "predicted_security_incident": False,
        "evidence_level": "LEVEL_0_NO_SECURITY_EVIDENCE",
        "features_observed": {
            "lines": n,
            "fatal_ratio": round(fatal_ratio, 4),
            "err_ratio": round(err_ratio, 4),
            "warn_ratio": round(warn_ratio, 4),
            "distinct_templates": distinct_templates,
        },
        "effect_authorized": False,
    }
