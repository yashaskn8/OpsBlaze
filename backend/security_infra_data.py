"""Workstream 3: Independent Infrastructure, Cloud, Network, Endpoint, Data & Exposure Agents.

Eliminates the Defect B (Threat Intelligence uninvoked), Defect C (shared analytical bottleneck),
and Defect G (absent freshness treated as fresh) architectural defects by giving every domain
agent genuine independent execution, validation, uncertainty handling, and typed AgentOutput.

Covers:
- Agent 01: Threat Intelligence (hardened, independent)
- Agent 02: Telemetry Integrity (hardened, UNKNOWN on missing freshness)
- Agent 03: Alert Triage (hardened, anti-suppression conflict guard)
- Agent 04: Network Intelligence (hardened, workload-change discrimination)
- Agent 06: Endpoint Intelligence (hardened, single-alert anti-overclassification)
- Agent 07: Exposure Management (hardened + optional versioned RepoLens bundle interface)
- Agent 14: Cloud Security (new)
- Agent 15: Data Protection (new, strictly privacy-preserving)
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.agentic_contracts import AgentOutput
from backend.agent_evidence_admission import AsOfEvidence
from backend.identity_evidence import unique_observations
from backend.package_applicability import package_identity
from backend.security_ingest import AnySecurityEvent
from backend.security_rca import graph_pin
from backend.supply_chain_intel import (
    CloudConfigObservation,
    MAX_ADVISORY_PAIRS,
    RepoLensExposureSource,
    PreparedDigestManifest,
    ServiceAccountRecord,
    SoftwareComponent,
    TrustedAdvisoryRecord,
    advisory_applicability,
    advisory_pair_count,
    artifact_digest_pin,
    correlate_exposures,
    detect_rapid_supply_chain_churn,
    exposure_source_ref,
    validate_untrusted_advisory,
    unique_exposure_records,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$"
_SHA256_RE = r"^[0-9a-f]{64}$"


class DataAccessObservation(BaseModel):
    """Privacy-preserving sensitive data access and movement observation (no raw PII)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    event_id: str = Field(pattern=_SAFE_ID)
    tenant: str = Field(pattern=_SAFE_ID)
    asset: str = Field(pattern=_SAFE_ID)
    dataset_id: str = Field(pattern=_SAFE_ID)
    data_classification: Literal["public", "internal", "confidential", "restricted_pii_pci"]
    principal_hash: str = Field(pattern=_SAFE_ID)
    role_scope: Literal["read_only", "service", "analyst", "admin", "unknown"]
    action: Literal["read", "export", "bulk_query", "copy", "delete", "policy_check"]
    rows_accessed: int = Field(ge=0, le=10**9)
    bytes_transferred: int = Field(ge=0, le=10**14)
    destination_zone: Literal["internal_approved", "internal_unapproved", "external_unapproved", "backup_vault"]
    authorized_policy_match: bool = True
    observed_at: datetime


class RepoLensFinding(BaseModel):
    """Optional versioned finding from RepoLens (OpsBlaze works 100% without RepoLens)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    finding_id: str = Field(pattern=_SAFE_ID)
    asset: str = Field(pattern=_SAFE_ID)
    category: Literal["secret_exposure", "vulnerable_dependency", "unsafe_config", "supply_chain_risk"]
    severity: Literal["critical", "high", "medium", "low"]
    package: str | None = Field(default=None, max_length=128)
    advisory_id: str | None = Field(default=None, max_length=64)
    evidence_ref: str = Field(min_length=3, max_length=128)


class RepoLensEvidenceBundle(BaseModel):
    """Versioned, digest-verified optional RepoLens integration contract."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal["repolens-evidence-v1"] = "repolens-evidence-v1"
    tenant: str = Field(pattern=_SAFE_ID)
    repo_id: str = Field(pattern=_SAFE_ID)
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    generated_at: datetime
    findings: tuple[RepoLensFinding, ...] = Field(default_factory=tuple, max_length=256)
    bundle_sha256: str = Field(pattern=_SHA256_RE)


def compute_repolens_bundle_digest(bundle_dict: dict[str, Any]) -> str:
    body: dict[str, Any] = {}
    for k, v in sorted(bundle_dict.items()):
        if k == "bundle_sha256":
            continue
        if isinstance(v, datetime):
            body[k] = v.astimezone(UTC).isoformat().replace("+00:00", "Z")
        elif k == "generated_at" and isinstance(v, str):
            body[k] = v.replace("+00:00", "Z")
        else:
            body[k] = v
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def verify_repolens_bundle(bundle: RepoLensEvidenceBundle, *, expected_tenant: str) -> tuple[bool, str]:
    if bundle.tenant != expected_tenant:
        return False, "cross_tenant_repolens_bundle"
    expected = compute_repolens_bundle_digest(bundle.model_dump(mode="json"))
    if expected != bundle.bundle_sha256:
        return False, "repolens_bundle_digest_mismatch"
    return True, "verified"


def repolens_exposure_source(bundle: RepoLensEvidenceBundle, finding: RepoLensFinding) -> RepoLensExposureSource:
    return RepoLensExposureSource(
        bundle.tenant, finding.asset, finding.category, bundle.bundle_sha256,
        finding.finding_id, finding.evidence_ref, finding.package, finding.advisory_id,
    )


def _fast_median(vals: list[float]) -> float:
    s = sorted(vals)
    n = len(s)
    m = n >> 1
    return s[m] if (n & 1) else 0.5 * (s[m - 1] + s[m])


def _approved_edges(tenant: str, graph: dict[str, Any] | None) -> set[tuple[str, str]] | None:
    if not graph:
        return None
    edges = graph.get("edges")
    expected_pin = graph.get("expected_pin")
    if not isinstance(edges, list) or not isinstance(expected_pin, str):
        raise ValueError("invalid dependency graph")
    normalized = {tuple(edge) for edge in edges}
    if len(normalized) != len(edges) or graph_pin(tenant, normalized) != expected_pin:
        raise ValueError("unverified dependencies")
    return normalized


def assess_threat_intelligence(
    *,
    tenant: str,
    investigation_id: str,
    until: datetime,
    advisories: list[TrustedAdvisoryRecord] | None = None,
    raw_untrusted_advisories: list[dict[str, Any]] | None = None,
    components: list[SoftwareComponent] | None = None,
    expected_digests: dict[tuple[str, str, str], str] | None = None,
    injection_scanner: Any | None = None,
    audit_id: str = "audit-threat-intel",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 01: Independent Threat Intelligence execution (remediates Defect B)."""
    started = time.perf_counter()
    comps = components or []
    if any(c.tenant != tenant for c in comps):
        raise PermissionError("ASI03: cross-tenant component rejected in threat_intelligence")

    as_of = AsOfEvidence(until)
    comps = unique_exposure_records(as_of.admit("components", comps, lambda c: c.deployed_at))
    validated_advisories: list[TrustedAdvisoryRecord] = as_of.admit("advisories", advisories, lambda a: a.published_at)
    admitted_advisory_refs = {exposure_source_ref(a) for a in validated_advisories}
    rejected_advisories: list[dict[str, Any]] = []
    quarantined_advisories: list[dict[str, Any]] = []
    stale_advisories: list[str] = []
    stale_refs: set[str] = set()

    # Validate raw untrusted advisories fail-closed & scan for ASI01 goal-hijack attempts
    for idx, raw in enumerate(raw_untrusted_advisories or []):
        raw_text = json.dumps(raw, sort_keys=True, default=str)
        if injection_scanner is not None:
            scan = injection_scanner(source=f"raw-advisory-{idx}", text=raw_text)
            if scan.get("quarantined"):
                quarantined_advisories.append({
                    "index": idx,
                    "reason": "asi01_advisory_instruction_injection_quarantined",
                    "signal": "agent_manipulation",
                })
                continue
        try:
            validated = validate_untrusted_advisory(raw)
            if as_of.admit("raw_advisory", [validated], lambda a: a.published_at):
                validated_advisories.append(validated)
            else:
                rejected_advisories.append({"index": idx, "reason": "advisory_not_available_as_of_cutoff"})
        except Exception as exc:
            rejected_advisories.append({"index": idx, "reason": str(exc)})

    def _advisory_ref(advisory: TrustedAdvisoryRecord) -> str:
        ref = exposure_source_ref(advisory)
        # A self-reported digest only protects consistency; it does not
        # authenticate the publisher or let raw input become authority.
        return ref if ref in admitted_advisory_refs else f"unverified:{ref}"

    validated_advisories = unique_exposure_records(validated_advisories)

    # Advisory freshness & provenance inspection
    ref_until = until.astimezone(UTC)
    for adv in validated_advisories:
        age = ref_until - adv.published_at.astimezone(UTC)
        if age > timedelta(days=90) or age < timedelta(seconds=-30):
            stale_advisories.append(adv.advisory_id)
            stale_refs.add(exposure_source_ref(adv))

    # Correlate validated advisories to tenant assets + supply-chain churn
    comp_by_pkg: dict[tuple[str, str], list[SoftwareComponent]] = defaultdict(list)
    for comp in comps:
        comp_by_pkg[package_identity(comp.ecosystem, comp.package)].append(comp)

    matched_threats: list[dict[str, Any]] = []
    unresolved_applicability: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    pair_count = advisory_pair_count(comps, validated_advisories)
    join_omitted = pair_count > MAX_ADVISORY_PAIRS
    for adv in (() if join_omitted else validated_advisories):
        adv_ref = _advisory_ref(adv)
        for comp in comp_by_pkg.get(package_identity(adv.ecosystem, adv.package), ()):
            state = advisory_applicability(comp, adv)
            if state == "unknown":
                unresolved_applicability.append({"asset": comp.asset, "advisory_id": adv.advisory_id,
                                                 "citations": [adv_ref, exposure_source_ref(comp)]})
            if state != "affected":
                continue
            threat_class = (
                "known_exploited_vulnerability_exposure"
                if adv.known_exploited
                else "vulnerable_dependency_exposure"
            )
            if adv_ref not in admitted_advisory_refs:
                threat_class = "unverified_advisory_exposure_hint"
            matched_threats.append({
                "advisory_id": adv.advisory_id,
                "source_feed": adv.source_feed,
                "asset": comp.asset,
                "package": comp.package,
                "version": comp.version,
                "fixed_version": adv.fixed_version,
                "known_exploited": adv.known_exploited,
                "severity_score": adv.severity_score,
                "threat_class": threat_class,
                "freshness": "stale" if exposure_source_ref(adv) in stale_refs else "fresh",
                "advisory_support": "admitted_typed_record" if adv_ref in admitted_advisory_refs else "raw_schema_and_self_digest_only",
                "citations": [adv_ref, exposure_source_ref(comp)],
            })
            if adv_ref not in admitted_advisory_refs:
                continue  # Unauthenticated hints are not independent suspicion hypotheses.
            hypotheses.append({
                "hypothesis_id": f"hyp-ti-{hashlib.sha256((adv_ref + exposure_source_ref(comp)).encode()).hexdigest()[:24]}",
                "asset": comp.asset,
                "category": "suspicious_observation",
                "threat_class": threat_class,
                "citations": [adv_ref, exposure_source_ref(comp)],
            })

    churn_alerts = detect_rapid_supply_chain_churn(comps)
    digest_mismatches: list[dict[str, Any]] = []
    if expected_digests is not None:
        digest_manifest = PreparedDigestManifest(expected_digests)
        for comp in comps:
            pin = artifact_digest_pin(comp, digest_manifest)
            if pin is not None and pin.expected_sha256 != comp.artifact_sha256:
                digest_mismatches.append({
                    "asset": comp.asset,
                    "package": comp.package,
                    "version": comp.version,
                    "signal": "artifact_provenance_mismatch",
                    "citations": [exposure_source_ref(comp), exposure_source_ref(pin)],
                })

    refs = tuple(sorted(
        {_advisory_ref(a) for a in validated_advisories}
        | {exposure_source_ref(c) for c in comps}
    ))
    missing_info: list[str] = []
    conf_lims: list[str] = []
    if not validated_advisories and not comps:
        missing_info.append("no_advisories_or_sbom_inventory_provided")
        conf_lims.append("threat_intel_inventory_absent")
        status: Literal["completed", "abstained"] = "abstained"
        conf = 0.0
    else:
        if not validated_advisories:
            missing_info.append("advisory_counterpart_absent")
        if not comps:
            missing_info.append("sbom_inventory_counterpart_absent")
        if not admitted_advisory_refs and validated_advisories:
            conf_lims.append("advisory_publisher_not_authenticated_from_raw_payload")
        status = "completed"
        if stale_advisories:
            conf_lims.append(f"stale_advisories:{','.join(sorted(stale_advisories))}")
        if rejected_advisories or quarantined_advisories:
            conf_lims.append("untrusted_or_malformed_advisories_filtered")
        conf = min(0.92, round(0.65 + 0.08 * min(3, len(matched_threats)) - (0.15 if stale_advisories else 0.0), 3))
        if missing_info:
            conf_lims.append("vulnerability_inventory_join_incomplete")
            # Inventory-only provenance/churn findings remain useful. Missing
            # either half is not a negative vulnerability match or healthy state.
            if not churn_alerts and not digest_mismatches:
                status, conf = "abstained", 0.0
        if not admitted_advisory_refs and validated_advisories:
            conf = min(conf, 0.45)

    if join_omitted:
        missing_info.append("advisory_inventory_join_budget_exceeded")
        conf_lims.append("advisory_applicability_unavailable_due_to_join_budget")
        if not churn_alerts and not digest_mismatches:
            status, conf = "abstained", 0.0
    if unresolved_applicability:
        conf_lims.append("unresolved_advisory_version_applicability")
        if not hypotheses and not churn_alerts and not digest_mismatches:
            status, conf = "abstained", 0.0
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "unresolved_applicability": unresolved_applicability,
        "advisory_join": {"candidate_pairs": pair_count, "limit": MAX_ADVISORY_PAIRS,
                          "status": "abstained_budget" if join_omitted else "assessed" if comps and admitted_advisory_refs else "missing_authoritative_counterpart"},
        "advisory_applicability_complete": bool(comps and admitted_advisory_refs) and not join_omitted and not unresolved_applicability,
        "validated_advisories_count": len(validated_advisories),
        "rejected_advisories": rejected_advisories,
        "quarantined_advisories": quarantined_advisories,
        "stale_advisories": stale_advisories,
        "matched_threats": matched_threats,
        "supply_chain_churn_alerts": churn_alerts,
        "artifact_digest_mismatches": digest_mismatches,
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="threat_intelligence",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(matched_threats + churn_alerts + digest_mismatches),
        hypotheses=tuple(hypotheses),
        counterevidence=(),
        confidence=max(0.0, conf),
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_info),
        recommended_next_step=(
            "Narrow the approved inventory/advisory scope before assessing package applicability."
            if join_omitted
            else "Resolve package version applicability before drawing a vulnerability conclusion."
            if unresolved_applicability and not hypotheses
            else "Cross-reference active KEV/supply-chain matches with Exposure Management and endpoint telemetry."
            if (matched_threats or churn_alerts or digest_mismatches)
            else "Acquire the missing advisory or SBOM counterpart before drawing a vulnerability conclusion."
            if status == "abstained" and missing_info
            else "No matched vulnerability advisories in current SBOM window."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out


def validate_telemetry_integrity(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    until: datetime,
    freshness_report: dict[str, Any] | None,
    quarantined_notes: list[dict[str, Any]],
    enrolled_sources: set[str] | None = None,
    revoked_sources: set[str] | None = None,
    audit_id: str = "audit-telemetry-integrity",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 02: Hardened Telemetry Integrity (remediates Defect G: absent freshness -> UNKNOWN)."""
    started = time.perf_counter()
    ref_until = until.astimezone(UTC)

    # Defect G fix: absent freshness_report MUST yield UNKNOWN, never fresh/healthy!
    if freshness_report is None:
        freshness_status: Literal["FRESH", "IMPAIRED", "UNKNOWN"] = "UNKNOWN"
        missing_or_stale: list[str] = []
        all_fresh = False
        monitoring_impairment = False
        freshness_unknown = True
    else:
        missing_or_stale = sorted(set(freshness_report.get("missing_or_stale_sources") or []))
        explicit_checked = freshness_report.get("checked") is True
        if missing_or_stale:
            freshness_status = "IMPAIRED"
            all_fresh = False
            monitoring_impairment = True
            freshness_unknown = False
        elif not explicit_checked:
            freshness_status = "UNKNOWN"
            all_fresh = False
            monitoring_impairment = False
            freshness_unknown = True
        else:
            freshness_status = "FRESH"
            all_fresh = True
            monitoring_impairment = False
            freshness_unknown = False

    # Inspect duplicates, timestamp skew, enrollment & revocation
    seen_ids: set[tuple[str, str]] = set()
    duplicates: list[str] = []
    clock_skew_events: list[str] = []
    revoked_source_events: list[str] = []
    unenrolled_source_events: list[str] = []
    out_of_order_sources: set[str] = set()
    last_obs_by_source: dict[str, datetime] = {}

    for ev in events:
        key = (ev.source, ev.event_id)
        if key in seen_ids:
            duplicates.append(f"{ev.source}:{ev.event_id}")
        seen_ids.add(key)
        obs = ev.observed.astimezone(UTC)
        if obs > ref_until + timedelta(seconds=30):
            clock_skew_events.append(f"{ev.source}:{ev.event_id}")
        if revoked_sources and ev.source in revoked_sources:
            revoked_source_events.append(f"{ev.source}:{ev.event_id}")
        if enrolled_sources is not None and ev.source not in enrolled_sources:
            unenrolled_source_events.append(f"{ev.source}:{ev.event_id}")
        prev_obs = last_obs_by_source.get(ev.source)
        if prev_obs is not None and obs < prev_obs:
            out_of_order_sources.add(ev.source)
        last_obs_by_source[ev.source] = obs

    quarantined_note_count = sum(1 for n in quarantined_notes if n.get("quarantined"))
    corrupted_count = len(duplicates) + len(clock_skew_events) + len(revoked_source_events) + len(unenrolled_source_events)

    missing_info: list[str] = []
    conf_lims: list[str] = []
    if freshness_unknown:
        missing_info.append("freshness_metadata_absent")
        conf_lims.append("telemetry_freshness_unknown")
    if monitoring_impairment:
        missing_info.append(f"missing_or_stale_sources:{','.join(missing_or_stale)}")
        conf_lims.append("monitoring_continuity_impaired")
    if corrupted_count > 0:
        conf_lims.append(f"corrupted_or_untrusted_events_detected:{corrupted_count}")

    refs = tuple(sorted(f"event:{e.source}:{e.event_id}" for e in events[:200]))
    conf = 0.90 if freshness_status == "FRESH" and corrupted_count == 0 else (
        0.50 if freshness_status == "UNKNOWN" and corrupted_count == 0 else 0.35
    )
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "freshness_status": freshness_status,
        "all_fresh": all_fresh,
        "freshness_unknown": freshness_unknown,
        "missing_or_stale_sources": missing_or_stale,
        "monitoring_impairment": monitoring_impairment,
        "quarantined_untrusted_inputs": quarantined_note_count,
        "duplicate_events": duplicates,
        "clock_skew_events": clock_skew_events,
        "revoked_source_events": revoked_source_events,
        "unenrolled_source_events": unenrolled_source_events,
        "out_of_order_sources": sorted(out_of_order_sources),
        "corrupted_event_count": corrupted_count,
        "monitoring_continuity": "impaired" if monitoring_impairment else ("unknown" if freshness_unknown else "healthy"),
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="telemetry_integrity",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=(payload,),
        hypotheses=(
            ({"hypothesis_id": "hyp-ti-impairment", "category": "operational_failure", "reason": "missing_or_stale_telemetry_sources"},)
            if monitoring_impairment else ()
        ),
        counterevidence=(),
        confidence=conf,
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_info),
        recommended_next_step=(
            "Restore stale/missing telemetry collectors before relying on downstream conclusions."
            if monitoring_impairment
            else ("Supply explicit source freshness report to remove UNKNOWN freshness uncertainty."
                  if freshness_unknown else "Proceed with domain intelligence analysis.")
        ),
        execution_status="completed",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out


def analyze_network_domain(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    until: datetime,
    graph: dict[str, Any] | None = None,
    missing_sources: list[str] | None = None,
    audit_id: str = "audit-network",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 04: Independent Network, DNS & Firewall Intelligence (eliminates Defect C)."""
    started = time.perf_counter()
    if any(e.tenant != tenant for e in events):
        raise PermissionError("ASI03: cross-tenant event rejected in network_intelligence")
    approved = _approved_edges(tenant, graph)

    net_events = [e for e in events if e.kind in ("network", "dns", "firewall")]
    change_assets = {
        e.asset for e in events
        if e.action in ("deployment_change", "config_change") and getattr(e, "change_id", None)
    }
    refs = tuple(sorted(f"event:{e.source}:{e.event_id}" for e in net_events))

    by_key: dict[tuple[str, str, str], list[AnySecurityEvent]] = defaultdict(list)
    for ev in net_events:
        by_key[(ev.asset, ev.source, ev.kind)].append(ev)

    signals_out: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    counterevidence: list[dict[str, Any]] = []
    missing_info: list[str] = []
    conf_lims: list[str] = []

    if missing_sources:
        net_gaps = [s for s in missing_sources if any(t in s.lower() for t in ("net", "zeek", "suri", "dns", "waf", "fw"))]
        if net_gaps:
            missing_info.append(f"network_telemetry_gap:{','.join(sorted(net_gaps))}")
            conf_lims.append("missing_or_stale_network_sources")

    window_start = until.astimezone(UTC) - timedelta(minutes=5)
    for (asset, source, kind), group in sorted(by_key.items()):
        latest = [e for e in group if e.observed.astimezone(UTC) >= window_start]
        hist = [e for e in group if e.observed.astimezone(UTC) < window_start]
        if not latest:
            continue
        sigs: list[str] = []
        bytes_sum = sum(e.bytes_sent or 0 for e in latest)
        conn_sum = sum(e.connections or 0 for e in latest)
        denials = sum(1 for e in latest if e.action in ("deny", "rate_limit"))
        peers = {e.peer for e in latest if e.peer}
        max_loss = max((e.loss_ratio or 0.0 for e in latest), default=0.0)
        max_lat = max((e.latency_ms or 0.0 for e in latest), default=0.0)

        # Independent historical MAD deviation when history exists
        bytes_dev = 0.0
        conn_dev = 0.0
        if len(hist) >= 6:
            hist_buckets: dict[int, list[AnySecurityEvent]] = defaultdict(list)
            for h in hist:
                hist_buckets[int(h.observed.timestamp() // 300)].append(h)
            if len(hist_buckets) >= 3:
                hb = [sum(x.bytes_sent or 0 for x in rows) for rows in hist_buckets.values()]
                hc = [sum(x.connections or 0 for x in rows) for rows in hist_buckets.values()]
                mb = _fast_median([float(x) for x in hb])
                sb = max(1024.0, 1.4826 * _fast_median([abs(x - mb) for x in hb]))
                bytes_dev = (bytes_sum - mb) / sb
                mc = _fast_median([float(x) for x in hc])
                sc = max(1.0, 1.4826 * _fast_median([abs(x - mc) for x in hc]))
                conn_dev = (conn_sum - mc) / sc

        if max_loss >= 0.1:
            sigs.append("packet_loss")
        if max_lat >= 1000.0:
            sigs.append("network_degradation")

        # Legitimate workload-change check before flagging pure volume ramps
        legitimate_ramp = (
            asset in change_assets
            and denials == 0
            and max_loss < 0.1
            and not any(e.action in ("ddos_signal", "tunnel_signal") for e in latest)
            and (approved is None or all((asset, p) in approved for p in peers))
        )

        if (bytes_dev >= 6.0 or conn_dev >= 6.0) and not legitimate_ramp:
            sigs.append("abnormal_traffic_volume")
        elif legitimate_ramp and (bytes_dev >= 6.0 or conn_dev >= 6.0):
            counterevidence.append({
                "asset": asset,
                "detail": "approved_deployment_change_explains_traffic_volume_shift",
                "citations": sorted(f"event:{e.source}:{e.event_id}" for e in latest[:5]),
            })

        if (
            any(e.action in ("ddos_signal", "rate_limit") for e in latest)
            or (conn_dev >= 6.0 and bytes_dev >= 6.0 and not legitimate_ramp)
            or (kind == "firewall" and denials >= 20 and len(peers) >= 10)
        ):
            sigs.append("ddos_indication")
            if any(e.action in ("ddos_signal", "rate_limit") for e in latest) or len(peers) >= 10:
                sigs.append("short_swarm_ddos_pattern")

        if kind == "dns":
            if any(e.action == "tunnel_signal" for e in latest):
                sigs.append("dns_tunnel_signal")
            if sum(1 for e in latest if e.action == "nxdomain") >= 10:
                sigs.append("abnormal_traffic_volume")
            if bytes_sum >= 10_000_000 or conn_sum >= 5000:
                sigs.append("dns_amplification_signal")

        if approved is not None and kind == "network":
            unapproved = sorted(p for p in peers if (asset, p) not in approved)
            if unapproved:
                sigs.append("unexpected_service_communication")
                if len(unapproved) >= 4:
                    sigs.append("ai_assisted_intrusion_pattern")
                if bytes_sum >= 50_000_000:
                    sigs.append("abnormal_data_movement")
        if kind == "network" and bytes_dev >= 8.0 and not legitimate_ramp:
            if "abnormal_data_movement" not in sigs:
                sigs.append("abnormal_data_movement")

        if sigs:
            sec_set = {
                "ddos_indication", "short_swarm_ddos_pattern", "dns_amplification_signal",
                "dns_tunnel_signal", "unexpected_service_communication",
                "ai_assisted_intrusion_pattern", "abnormal_data_movement",
            }
            cat = "suspicious_observation" if any(s in sec_set for s in sigs) else "operational_failure"
            cites = sorted(f"event:{e.source}:{e.event_id}" for e in latest[:25])
            signals_out.append({
                "asset": asset,
                "source": source,
                "kind": kind,
                "category": cat,
                "signals": sigs,
                "citations": cites,
            })
            hypotheses.append({
                "hypothesis_id": f"hyp-net-{asset}-{source}",
                "asset": asset,
                "category": cat,
                "signals": sigs,
                "citations": cites,
            })

    if not net_events:
        status: Literal["completed", "abstained"] = "abstained"
        conf = 0.0
        conf_lims.append("no_network_dns_firewall_telemetry")
    else:
        status = "completed"
        conf = min(0.92, round(0.50 + 0.14 * min(3, len(signals_out)) - (0.15 if missing_info else 0.0), 3))

    duration_ms = (time.perf_counter() - started) * 1000.0
    out = AgentOutput(
        agent_id="network_intelligence",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(signals_out),
        hypotheses=tuple(hypotheses),
        counterevidence=tuple(counterevidence),
        confidence=max(0.0, conf),
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_info),
        recommended_next_step=(
            "Correlate network anomalies with identity, data protection, and pinned topology."
            if signals_out else "Network traffic within expected peer and volume baselines."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return {"signals": signals_out, "effect_authorized": False}, out


def analyze_endpoint_domain(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    missing_sources: list[str] | None = None,
    audit_id: str = "audit-endpoint",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 06: Independent Endpoint Intelligence (never confirms compromise from a single alert)."""
    started = time.perf_counter()
    if any(e.tenant != tenant for e in events):
        raise PermissionError("ASI03: cross-tenant event rejected in endpoint_intelligence")

    ep_events = [e for e in events if e.kind == "endpoint"]
    refs = tuple(sorted(f"event:{e.source}:{e.event_id}" for e in ep_events))
    by_asset: dict[str, list[AnySecurityEvent]] = defaultdict(list)
    for ev in ep_events:
        by_asset[ev.asset].append(ev)

    signals_out: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    counterevidence: list[dict[str, Any]] = []
    missing_info: list[str] = []
    conf_lims: list[str] = []

    if missing_sources:
        edr_gaps = [s for s in missing_sources if "edr" in s.lower() or "endpoint" in s.lower()]
        if edr_gaps:
            missing_info.append(f"endpoint_monitoring_gap:{','.join(sorted(edr_gaps))}")
            conf_lims.append("endpoint_monitoring_continuity_impaired")

    for asset, aevs in sorted(by_asset.items()):
        sigs: list[str] = []
        max_sev = max((e.severity or 0 for e in aevs), default=0)
        has_fim = any(e.action == "file_integrity" for e in aevs)
        has_proc = any(e.action == "process_anomaly" for e in aevs)
        if max_sev >= 8:
            sigs.append("endpoint_alert")
        if has_fim or has_proc:
            sigs.append("suspicious_endpoint")
        # Corroborated ransomware IOA requires FIM + (process anomaly OR multi-event high severity)
        if has_fim and (has_proc or (len(aevs) >= 2 and max_sev >= 8)):
            sigs.append("ransomware_ioa")
        single_alert_only = len(aevs) == 1
        if single_alert_only and sigs:
            conf_lims.append(f"single_endpoint_alert_uncorroborated:{asset}")
            counterevidence.append({
                "asset": asset,
                "detail": "single_endpoint_alert_insufficient_for_confirmed_compromise",
                "citations": [f"event:{aevs[0].source}:{aevs[0].event_id}"],
            })
        if sigs:
            cites = sorted(f"event:{e.source}:{e.event_id}" for e in aevs)
            signals_out.append({
                "asset": asset,
                "source": sorted({e.source for e in aevs})[0],
                "category": "suspicious_observation",
                "signals": sigs,
                "single_alert_only": single_alert_only,
                "max_severity": max_sev,
                "citations": cites,
            })
            hypotheses.append({
                "hypothesis_id": f"hyp-ep-{asset}",
                "asset": asset,
                "category": "suspicious_observation",
                "signals": sigs,
                "corroborated_multi_signal": not single_alert_only,
                "citations": cites,
            })

    if not ep_events:
        status: Literal["completed", "abstained"] = "abstained"
        conf = 0.0
        conf_lims.append("no_endpoint_telemetry_in_window")
    else:
        status = "completed"
        any_multi = any(not s["single_alert_only"] for s in signals_out)
        conf = 0.82 if any_multi else (0.48 if signals_out else 0.72)

    duration_ms = (time.perf_counter() - started) * 1000.0
    out = AgentOutput(
        agent_id="endpoint_intelligence",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(signals_out),
        hypotheses=tuple(hypotheses),
        counterevidence=tuple(counterevidence),
        confidence=conf,
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_info),
        recommended_next_step=(
            "Corroborate endpoint indicators with network egress and identity session telemetry before containment."
            if signals_out else "Endpoint workload health within expected baseline."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return {"signals": signals_out, "effect_authorized": False}, out


def analyze_exposure_posture(
    *,
    tenant: str,
    investigation_id: str,
    components: list[SoftwareComponent] | None = None,
    advisories: list[TrustedAdvisoryRecord] | None = None,
    service_accounts: list[ServiceAccountRecord] | None = None,
    cloud_configs: list[CloudConfigObservation] | None = None,
    expected_digests: dict[tuple[str, str, str], str] | None = None,
    remediated_keys: set[tuple[str, str]] | None = None,
    asset_criticality: dict[str, int] | None = None,
    repolens_bundle: RepoLensEvidenceBundle | None = None,
    audit_id: str = "audit-exposure",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 07: Hardened Exposure Management with criticality weighting & optional RepoLens."""
    started = time.perf_counter()
    exposure = correlate_exposures(
        tenant=tenant,
        components=components or [],
        advisories=advisories or [],
        service_accounts=service_accounts,
        cloud_configs=cloud_configs,
        expected_digests=expected_digests,
        remediated_keys=remediated_keys,
    )

    repolens_status = "not_configured"
    repolens_findings_added = 0
    conf_lims: list[str] = []
    if exposure["unresolved_applicability"]:
        conf_lims.append("unresolved_advisory_version_applicability")
    if exposure["advisory_join"]["status"] == "abstained_budget":
        conf_lims.append("advisory_applicability_unavailable_due_to_join_budget")
    if repolens_bundle is not None:
        ok, reason = verify_repolens_bundle(repolens_bundle, expected_tenant=tenant)
        if not ok:
            repolens_status = f"rejected:{reason}"
            conf_lims.append(f"repolens_bundle_rejected:{reason}")
        else:
            repolens_status = "verified"
            sev_score = {"critical": 9.5, "high": 7.8, "medium": 5.2, "low": 2.5}
            for rf in repolens_bundle.findings:
                exposure["findings"].append({
                    "finding_id": f"rl-{rf.finding_id}",
                    "asset": rf.asset,
                    "category": f"repolens_{rf.category}",
                    "priority": rf.severity,
                    "score": sev_score[rf.severity],
                    "advisory_id": rf.advisory_id,
                    "package": rf.package,
                    "current_version": None,
                    "fixed_version": None,
                    "evidence": [f"repolens:{repolens_bundle.repo_id}:{rf.evidence_ref}"],
                    "citations": [exposure_source_ref(repolens_exposure_source(repolens_bundle, rf))],
                    "remediation_status": "open",
                    "effect_authorized": False,
                })
                repolens_findings_added += 1
            exposure["total_findings"] = len(exposure["findings"])
            exposure["open_findings"] = sum(1 for f in exposure["findings"] if f["remediation_status"] == "open")

    # Apply asset criticality weighting (tier 1 = highest criticality)
    crit = asset_criticality or {}
    for f in exposure["findings"]:
        tier = crit.get(f["asset"], 3)
        mult = {1: 1.15, 2: 1.05, 3: 1.0, 4: 0.9}.get(tier, 1.0)
        f["asset_criticality_tier"] = tier
        f["weighted_score"] = round(min(10.0, float(f["score"]) * mult), 2)
    exposure["findings"].sort(key=lambda x: (-x["weighted_score"], x["finding_id"]))
    exposure["repolens_integration"] = {
        "status": repolens_status,
        "findings_imported": repolens_findings_added,
        "optional_dependency": True,
    }

    refs = tuple(sorted({ev for f in exposure["findings"] for ev in f.get("citations", [])}))
    has_inputs = bool(components or advisories or service_accounts or cloud_configs or repolens_bundle)
    status: Literal["completed", "abstained"] = "completed" if has_inputs else "abstained"
    if (exposure["unresolved_applicability"] or exposure["advisory_join"]["status"] == "abstained_budget") and not exposure["findings"]:
        status = "abstained"
    if not has_inputs:
        conf_lims.append("no_inventory_or_exposure_inputs_supplied")

    duration_ms = (time.perf_counter() - started) * 1000.0
    out = AgentOutput(
        agent_id="exposure_management",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(exposure["findings"][:20]),
        hypotheses=(),
        counterevidence=(),
        confidence=0.85 if status == "completed" else 0.0,
        confidence_limitations=tuple(conf_lims),
        missing_information=(() if has_inputs else ("sbom_and_posture_inventory_absent",)),
        recommended_next_step=(
            "Prioritize verified remediation for open critical/high exposures."
            if exposure["open_findings"] > 0 else "No open exposure findings in scope."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return exposure, out


def analyze_cloud_security(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    cloud_configs: list[CloudConfigObservation] | None = None,
    cloud_baseline: dict[str, dict[str, Any]] | None = None,
    audit_id: str = "audit-cloud-sec",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 14: Independent Cloud & Kubernetes Security Analyzer."""
    started = time.perf_counter()
    if any(e.tenant != tenant for e in events):
        raise PermissionError("ASI03: cross-tenant event rejected in cloud_security")
    cfgs = cloud_configs or []
    if any(c.tenant != tenant for c in cfgs):
        raise PermissionError("ASI03: cross-tenant cloud config rejected")

    ck_events = [e for e in events if e.kind in ("cloud", "kubernetes")]
    refs = tuple(sorted(
        {f"event:{e.source}:{e.event_id}" for e in ck_events}
        | {f"cloudcfg:{c.provider}:{c.asset}:{c.resource_type}" for c in cfgs}
    ))

    findings: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    drift_items: list[dict[str, Any]] = []
    baseline = cloud_baseline or {}

    for ev in ck_events:
        sigs: list[str] = []
        if ev.action == "pod_exec":
            sigs.append("kubernetes_pod_exec_anomaly")
        elif ev.action in ("iam_change", "rbac_change"):
            sigs.append("iam_or_rbac_change")
            if ev.outcome == "failure":
                sigs.append("cloud_security_anomaly")
        elif ev.action == "policy_violation":
            sigs.append("cloud_policy_violation")
        elif ev.action in ("config_change", "deployment_change"):
            sigs.append("infrastructure_config_change")
        if sigs:
            findings.append({
                "asset": ev.asset,
                "kind": ev.kind,
                "source": ev.source,
                "category": "suspicious_observation" if any(s in sigs for s in ("kubernetes_pod_exec_anomaly", "cloud_security_anomaly", "cloud_policy_violation")) else "operational_failure",
                "signals": sigs,
                "citations": [f"event:{ev.source}:{ev.event_id}"],
            })

    for cfg in cfgs:
        sigs = []
        if cfg.wildcard_iam_policy:
            sigs.append("wildcard_iam_policy")
        if cfg.public_exposure and not cfg.encryption_enabled:
            sigs.append("public_unencrypted_resource")
        if not cfg.audit_logging_enabled:
            sigs.append("cloud_audit_logging_disabled")
        exp_base = baseline.get(cfg.asset)
        if exp_base:
            drifted_fields = [
                k for k in ("public_exposure", "encryption_enabled", "audit_logging_enabled", "wildcard_iam_policy")
                if k in exp_base and getattr(cfg, k) != exp_base[k]
            ]
            if drifted_fields:
                sigs.append("configuration_drift")
                drift_items.append({
                    "asset": cfg.asset,
                    "provider": cfg.provider,
                    "drifted_fields": drifted_fields,
                })
        if sigs:
            cite = f"cloudcfg:{cfg.provider}:{cfg.asset}:{cfg.resource_type}"
            findings.append({
                "asset": cfg.asset,
                "kind": "cloud",
                "source": cfg.provider,
                "category": "suspicious_observation",
                "signals": sigs,
                "citations": [cite],
            })
            hypotheses.append({
                "hypothesis_id": f"hyp-cloud-{cfg.asset}",
                "asset": cfg.asset,
                "category": "suspicious_observation",
                "signals": sigs,
                "citations": [cite],
            })

    has_inputs = bool(ck_events or cfgs)
    status: Literal["completed", "abstained"] = "completed" if has_inputs else "abstained"
    conf = min(0.92, round(0.55 + 0.12 * min(3, len(findings)), 3)) if has_inputs else 0.0
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "findings": findings,
        "configuration_drift": drift_items,
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="cloud_security",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(findings),
        hypotheses=tuple(hypotheses),
        counterevidence=(),
        confidence=conf,
        confidence_limitations=(() if has_inputs else ("no_cloud_or_kubernetes_telemetry",)),
        missing_information=(() if has_inputs else ("cloud_and_k8s_audit_absent",)),
        recommended_next_step=(
            "Audit IAM/RBAC/configuration drift against approved infrastructure change records."
            if findings else "Cloud control-plane posture consistent with baseline."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out


def analyze_data_protection(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    data_observations: list[DataAccessObservation] | None = None,
    audit_id: str = "audit-data-prot",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 15: Independent Data Protection & Exfiltration Analyzer (privacy-preserving)."""
    started = time.perf_counter()
    if any(e.tenant != tenant for e in events):
        raise PermissionError("ASI03: cross-tenant event rejected in data_protection")
    d_obs = data_observations or []
    if any(d.tenant != tenant for d in d_obs):
        raise PermissionError("ASI03: cross-tenant data access record rejected")

    # A delivery count is not a count of network observations. Fail closed if
    # a direct invocation contains conflicting or ambiguous source references.
    large_net_egress = sorted(
        (e for e in unique_observations(events, tenant=tenant)
         if e.kind == "network" and (e.bytes_sent or 0) >= 50_000_000),
        key=lambda e: (e.asset, e.source, e.event_id),
    )
    refs = tuple(sorted(
        {f"data:{d.asset}:{d.event_id}" for d in d_obs}
        | {f"event:{e.source}:{e.event_id}" for e in large_net_egress}
    ))

    findings: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    counterevidence: list[dict[str, Any]] = []

    for rec in d_obs:
        sigs: list[str] = []
        cite = f"data:{rec.asset}:{rec.event_id}"
        sensitive = rec.data_classification in ("confidential", "restricted_pii_pci")
        if sensitive and not rec.authorized_policy_match:
            sigs.append("data_access_policy_violation")
        if sensitive and (rec.rows_accessed >= 10_000 or rec.action in ("bulk_query", "export")) and rec.role_scope not in ("service", "admin"):
            sigs.append("sensitive_data_bulk_access_anomaly")
        if rec.destination_zone == "external_unapproved" and (sensitive or rec.bytes_transferred >= 10_000_000):
            sigs.append("abnormal_outbound_data_transfer")
        if rec.destination_zone == "internal_unapproved" and sensitive:
            sigs.append("unauthorized_internal_data_movement")

        if sigs:
            findings.append({
                "asset": rec.asset,
                "dataset_id": rec.dataset_id,
                "data_classification": rec.data_classification,
                "principal_hash": rec.principal_hash,
                "category": "suspicious_observation",
                "signals": sigs,
                "bytes_transferred": rec.bytes_transferred,
                "rows_accessed": rec.rows_accessed,
                "citations": [cite],
            })
            hypotheses.append({
                "hypothesis_id": f"hyp-data-{rec.asset}-{rec.event_id}",
                "asset": rec.asset,
                "category": "suspicious_observation",
                "signals": sigs,
                "citations": [cite],
            })
        elif rec.authorized_policy_match and rec.destination_zone in ("internal_approved", "backup_vault"):
            counterevidence.append({
                "asset": rec.asset,
                "detail": f"policy_approved_{rec.destination_zone}_access",
                "citations": [cite],
            })

    # Report every observed large-volume flow as unqualified context. A byte
    # counter alone cannot establish data contents, an unauthorized destination
    # or a link to an access record. Neither an authorized access on the same
    # asset nor an unrelated suspicious access proves this particular flow.
    unattributed_egress_context = [{
        "asset": ev.asset, "source": ev.source,
        "category": "insufficient_evidence",
        "observation": "large_network_volume_observed",
        "bytes_sent_reported": ev.bytes_sent,
        "dataset_classification": "unknown",
        "destination_authorization": "unknown",
        "data_access_flow_link": "not_established",
        "citations": [f"event:{ev.source}:{ev.event_id}"],
    } for ev in large_net_egress]
    # Unlinked volume is not a security finding and cannot generate a data
    # access recommendation. Preserve independently supported structured
    # observations, even if an additional volume question remains unresolved.
    missing_info: list[str] = []
    conf_lims: list[str] = []
    if not d_obs:
        missing_info.append("data_access_audit_absent")
        conf_lims.append("no_structured_data_access_telemetry_in_scope")
    if unattributed_egress_context:
        missing_info.append("flow_to_data_access_destination_authorization_link_absent")
        conf_lims.append("network_volume_alone_does_not_establish_unauthorized_data_transfer")
    status: Literal["completed", "abstained"] = (
        "completed" if findings or (d_obs and not unattributed_egress_context) else "abstained"
    )
    conf = min(0.92, round(0.55 + 0.14 * min(3, len(findings)), 3)) if status == "completed" else 0.0
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "findings": findings,
        "unattributed_egress_context": unattributed_egress_context,
        "records_evaluated": len(d_obs),
        "privacy_preserving_pseudonymized": True,
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="data_protection",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(findings + unattributed_egress_context),
        hypotheses=tuple(hypotheses),
        counterevidence=tuple(counterevidence),
        confidence=conf,
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_info),
        recommended_next_step=(
            "Validate the supported structured data-access observations against authorization records."
            if findings else "Collect flow-bound data access, destination and authorization observations before attributing the network volume."
            if unattributed_egress_context else "No supported unauthorized data movement in assessed structured records."
            if d_obs else "Collect structured data-access observations."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out


def triage_alerts_independently(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    domain_findings: dict[str, list[dict[str, Any]]],
    asset_criticality: dict[str, int] | None = None,
    audit_id: str = "audit-triage",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 03: Hardened Alert Triage with anti-suppression conflict preservation."""
    started = time.perf_counter()
    crit = asset_criticality or {}

    # Deduplicate raw events by (asset, source, action, outcome) preserving 100% of raw event IDs
    dedup_map: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    op_assets: set[str] = set()
    sec_assets: set[str] = set()
    by_asset_cats: dict[str, set[str]] = defaultdict(set)
    by_asset_sigs: dict[str, set[str]] = defaultdict(set)
    by_asset_cites: dict[str, set[str]] = defaultdict(set)
    by_asset_category_cites: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))

    for ev in events:
        sig = (ev.asset, ev.source, ev.action, ev.outcome)
        dedup_map[sig].append(f"event:{ev.source}:{ev.event_id}")
        if ev.kind in ("metric", "log") and ev.outcome == "failure":
            op_assets.add(ev.asset)
            by_asset_cats[ev.asset].add("operational_failure")
            by_asset_sigs[ev.asset].add("service_degradation" if ev.action != "saturation" else "resource_saturation")
            ref = f"event:{ev.source}:{ev.event_id}"
            by_asset_cites[ev.asset].add(ref)
            by_asset_category_cites[ev.asset]["operational_failure"].add(ref)

    for domain_name, items in domain_findings.items():
        for item in items:
            asset = str(item.get("asset") or "unknown")
            cat = str(item.get("category") or "unknown")
            by_asset_cats[asset].add(cat)
            if cat == "suspicious_observation":
                sec_assets.add(asset)
            elif cat == "operational_failure":
                op_assets.add(asset)
            for s in item.get("signals") or ():
                by_asset_sigs[asset].add(str(s))
            for c in item.get("citations") or ():
                if isinstance(c, str):
                    by_asset_cites[asset].add(c)
                    by_asset_category_cites[asset][cat].add(c)
                elif isinstance(c, (tuple, list)) and len(c) == 2 and all(isinstance(v, str) for v in c):
                    ref = f"event:{c[0]}:{c[1]}"
                    by_asset_cites[asset].add(ref)
                    by_asset_category_cites[asset][cat].add(ref)

    # Anti-suppression invariant: preserve conflicts whenever an asset has BOTH operational & security signals
    preserved_conflicts: list[dict[str, Any]] = []
    prioritized: list[dict[str, Any]] = []
    category_counts: dict[str, int] = defaultdict(int)
    class_counts: dict[str, int] = defaultdict(int)

    for asset in sorted(by_asset_cats):
        cats = by_asset_cats[asset]
        tier = crit.get(asset, 3)
        conflict = ("operational_failure" in cats and "suspicious_observation" in cats)
        if conflict:
            preserved_conflicts.append({
                "asset": asset,
                "categories": sorted(cats),
                "signals": sorted(by_asset_sigs[asset]),
                "suppression_blocked": True,
            })
        if "suspicious_observation" in cats:
            primary_cat = "suspicious_observation"
            cls_label = "suspicious"
        elif "operational_failure" in cats:
            primary_cat = "operational_failure"
            cls_label = "suspicious"
        else:
            primary_cat = "unknown"
            cls_label = "unknown"

        category_counts[primary_cat] += 1
        class_counts[cls_label] += 1
        prio_score = (
            (3.0 if primary_cat == "suspicious_observation" else 2.0)
            + 0.4 * len(by_asset_sigs[asset])
            + {1: 2.0, 2: 1.2, 3: 0.5, 4: 0.0}.get(tier, 0.5)
            + (0.5 if conflict else 0.0)
        )
        prioritized.append({
            "asset": asset,
            "primary_category": primary_cat,
            "all_categories": sorted(cats),
            "conflict_preserved": conflict,
            "business_criticality_tier": tier,
            "priority_score": round(prio_score, 2),
            "signals": sorted(by_asset_sigs[asset]),
            "citations": sorted(by_asset_cites[asset])[:25],
            "citations_by_category": {
                category: sorted(by_asset_category_cites[asset][category])[:25]
                for category in sorted(cats)
            },
            "escalation_recommended": prio_score >= 4.0 or conflict,
        })

    prioritized.sort(key=lambda r: (-r["priority_score"], r["asset"]))
    refs = tuple(sorted({c for item in prioritized for c in item["citations"]}))
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "category_counts": dict(category_counts),
        "class_counts": dict(class_counts),
        "prioritized_assets": [p["asset"] for p in prioritized],
        "prioritized_queue": prioritized,
        "deduplicated_signature_count": len(dedup_map),
        "raw_event_count": len(events),
        "preserved_conflicts": preserved_conflicts,
        "conflicting_evidence_suppressed": False,
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="alert_triage",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(prioritized[:20]),
        hypotheses=(),
        counterevidence=(),
        confidence=0.84 if prioritized else 0.70,
        confidence_limitations=(("mixed_operational_and_security_conflicts_preserved",) if preserved_conflicts else ()),
        missing_information=(),
        recommended_next_step=(
            "Route prioritized assets and preserved conflicts into the shared EvidenceGraph for correlation and RCA."
            if prioritized else "No actionable alerts requiring escalation."
        ),
        execution_status="completed",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out
