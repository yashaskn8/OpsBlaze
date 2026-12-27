"""Supply-chain, SBOM, identity-asset relationship, cloud-config and advisory intelligence.

Treats all external threat advisories (CISA KEV, OSV, vendor bulletins) as UNTRUSTED data
until schema-, provenance-, and digest-validated. Correlates advisories strictly against
approved tenant asset/SBOM inventory without probing external systems or authorizing changes.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

_ID_RE = r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$"
_SHA256_RE = r"^[0-9a-f]{64}$"
_CVE_OR_OSV_RE = re.compile(r"^(CVE-\d{4}-\d{4,7}|GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}|OSV-[A-Za-z0-9_-]{4,64})$")


class SoftwareComponent(BaseModel):
    """Approved SBOM / dependency entry attached to an enrolled asset."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    tenant: str = Field(pattern=_ID_RE)
    asset: str = Field(pattern=_ID_RE)
    ecosystem: Literal["pypi", "npm", "golang", "deb", "rpm", "container", "binary"]
    package: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    artifact_sha256: str = Field(pattern=_SHA256_RE)
    signed_provenance: bool = False
    deployed_at: datetime


class TrustedAdvisoryRecord(BaseModel):
    """Schema-validated defensive advisory record (CISA KEV / OSV / official vendor)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    advisory_id: str = Field(min_length=6, max_length=64)
    source_feed: Literal["cisa_kev", "osv", "vendor_official"]
    ecosystem: Literal["pypi", "npm", "golang", "deb", "rpm", "container", "binary"]
    package: str = Field(min_length=1, max_length=128)
    affected_versions: tuple[str, ...] = Field(min_length=1, max_length=64)
    fixed_version: str | None = Field(default=None, max_length=64)
    severity_score: float = Field(ge=0.0, le=10.0)
    known_exploited: bool = False
    published_at: datetime
    source_digest: str = Field(pattern=_SHA256_RE)


class ServiceAccountRecord(BaseModel):
    """Explicit service-account & privilege inventory record."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    tenant: str = Field(pattern=_ID_RE)
    principal_hash: str = Field(pattern=_ID_RE)
    asset: str = Field(pattern=_ID_RE)
    role_scope: Literal["read_only", "operator", "admin", "cluster_admin"]
    mfa_enforced: bool = True
    key_age_days: int = Field(ge=0, le=3650)
    allowed_assets: tuple[str, ...] = Field(default_factory=tuple, max_length=64)


class CloudConfigObservation(BaseModel):
    """Read-only cloud or Kubernetes configuration posture observation."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    tenant: str = Field(pattern=_ID_RE)
    asset: str = Field(pattern=_ID_RE)
    provider: Literal["aws", "gcp", "azure", "kubernetes", "on_prem"]
    resource_type: str = Field(min_length=2, max_length=64)
    public_exposure: bool = False
    encryption_enabled: bool = True
    audit_logging_enabled: bool = True
    wildcard_iam_policy: bool = False
    observed_at: datetime


@dataclass(frozen=True)
class ArtifactDigestPin:
    ecosystem: str
    package: str
    version: str
    expected_sha256: str


@dataclass(frozen=True)
class RepoLensExposureSource:
    """One finding from a digest-checked, admitted optional bundle."""

    tenant: str
    asset: str
    category: str
    bundle_sha256: str
    finding_id: str
    evidence_ref: str
    package: str | None
    advisory_id: str | None


ExposureSource = (
    SoftwareComponent | TrustedAdvisoryRecord | ServiceAccountRecord
    | CloudConfigObservation | ArtifactDigestPin | RepoLensExposureSource
)


def exposure_source_ref(source: ExposureSource) -> str:
    """Content-bound input handle, distinct from an agent's derived explanation tokens."""
    body = source.model_dump(mode="json") if isinstance(source, BaseModel) else asdict(source)
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return f"exposure_record:{type(source).__name__}:{digest}"


def artifact_digest_pin(component: SoftwareComponent, expected_digests: dict[tuple[str, str, str], str] | None) -> ArtifactDigestPin | None:
    key = (component.ecosystem, component.package.lower(), component.version)
    value = (expected_digests or {}).get(key)
    if not isinstance(value, str) or re.fullmatch(_SHA256_RE, value) is None:
        return None
    return ArtifactDigestPin(*key, value)


def exposure_claim_supported(
    observation: dict[str, Any], citations: tuple[str, ...],
    authoritative_sources: dict[str, ExposureSource], tenant: str,
    remediated_keys: set[tuple[str, str]] | None = None,
) -> bool:
    """Independently check the actual source records, not a domain's prose or assertion.

    A vulnerability needs its affected inventory AND matching advisory; an
    artifact mismatch needs its actual inventory AND corresponding pinned hash.
    This is analytical provenance, never publisher or execution authorization.
    """
    declared = observation.get("citations") or ()
    if (not isinstance(declared, (tuple, list)) or not declared or len(declared) > 2
            or not all(isinstance(ref, str) for ref in declared)
            or set(declared) != set(citations) or len(declared) != len(citations)
            or len(set(declared)) != len(declared)
            or observation.get("remediation_status") != "open"):
        return False
    records = [authoritative_sources.get(ref) for ref in declared]
    if any(not isinstance(row, (SoftwareComponent, TrustedAdvisoryRecord, ServiceAccountRecord,
                               CloudConfigObservation, ArtifactDigestPin, RepoLensExposureSource))
           or exposure_source_ref(row) != ref for row, ref in zip(records, declared)):
        return False
    asset, category = observation.get("asset"), observation.get("category")
    if not isinstance(asset, str) or not asset:
        return False
    local = [row for row in records if isinstance(row, (SoftwareComponent, ServiceAccountRecord, CloudConfigObservation, RepoLensExposureSource))]
    if len(local) != 1 or local[0].asset != asset or local[0].tenant != tenant:
        return False
    primary = local[0]
    if category == "known_vulnerability_exposure" and isinstance(primary, SoftwareComponent) and len(records) == 2:
        advisory = next((r for r in records if isinstance(r, TrustedAdvisoryRecord)), None)
        return bool(advisory and advisory.ecosystem == primary.ecosystem
                    and advisory.package.lower() == primary.package.lower()
                    and primary.version in advisory.affected_versions
                    and observation.get("advisory_id") == advisory.advisory_id
                    and (primary.asset, advisory.advisory_id) not in (remediated_keys or ())
                    and observation.get("package") == primary.package
                    and observation.get("current_version") == primary.version
                    and observation.get("fixed_version") == advisory.fixed_version)
    if category == "artifact_provenance_mismatch" and isinstance(primary, SoftwareComponent) and len(records) == 2:
        pin = next((r for r in records if isinstance(r, ArtifactDigestPin)), None)
        return bool(pin and (pin.ecosystem, pin.package, pin.version) == (primary.ecosystem, primary.package.lower(), primary.version)
                    and pin.expected_sha256 != primary.artifact_sha256
                    and observation.get("package") == primary.package
                    and observation.get("current_version") == primary.version)
    if len(records) != 1:
        return False
    if category == "identity_posture_risk" and isinstance(primary, ServiceAccountRecord):
        return (primary.role_scope in ("admin", "cluster_admin") and not primary.mfa_enforced) or primary.key_age_days >= 180
    if category == "cloud_configuration_exposure" and isinstance(primary, CloudConfigObservation):
        return (primary.public_exposure and not primary.encryption_enabled) or primary.wildcard_iam_policy or not primary.audit_logging_enabled
    if isinstance(primary, RepoLensExposureSource):
        return (category == f"repolens_{primary.category}" and category in {
            "repolens_secret_exposure", "repolens_vulnerable_dependency", "repolens_unsafe_config", "repolens_supply_chain_risk",
        } and observation.get("package") == primary.package and observation.get("advisory_id") == primary.advisory_id)
    return False


@dataclass(frozen=True)
class ExposureFinding:
    finding_id: str
    tenant: str
    asset: str
    category: str
    priority: Literal["critical", "high", "medium", "low"]
    score: float
    advisory_id: str | None
    package: str | None
    current_version: str | None
    fixed_version: str | None
    evidence: tuple[str, ...]
    citations: tuple[str, ...]
    remediation_status: Literal["open", "mitigated_verified", "remediated_verified"] = "open"
    effect_authorized: bool = False


def compute_advisory_digest(raw: dict[str, Any]) -> str:
    """Deterministic SHA-256 digest over canonical advisory fields (excluding source_digest)."""
    body = {k: v for k, v in sorted(raw.items()) if k != "source_digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def validate_untrusted_advisory(raw: dict[str, Any]) -> TrustedAdvisoryRecord:
    """Validate an untrusted external advisory payload before allowing inventory correlation."""
    if not isinstance(raw, dict):
        raise ValueError("advisory payload must be an object")
    adv_id = str(raw.get("advisory_id") or "")
    if not _CVE_OR_OSV_RE.fullmatch(adv_id):
        raise ValueError(f"invalid advisory identifier format: {adv_id!r}")
    expected_digest = compute_advisory_digest(raw)
    provided_digest = str(raw.get("source_digest") or "")
    if provided_digest != expected_digest:
        raise ValueError("advisory source_digest mismatch; untrusted payload rejected")
    affected = raw.get("affected_versions")
    if isinstance(affected, list):
        raw = {**raw, "affected_versions": tuple(affected)}
    pub = raw.get("published_at")
    if isinstance(pub, str):
        parsed = datetime.fromisoformat(pub)
        if parsed.tzinfo is None:
            raise ValueError("published_at must be timezone-aware UTC")
        raw = {**raw, "published_at": parsed.astimezone(UTC)}
    return TrustedAdvisoryRecord.model_validate(raw)


def verify_artifact_provenance(
    component: SoftwareComponent,
    expected_digests: dict[tuple[str, str, str], str],
) -> dict[str, Any]:
    """Verify component SHA-256 against pinned release digest manifest."""
    key = (component.ecosystem, component.package.lower(), component.version)
    expected = expected_digests.get(key)
    if not isinstance(expected, str) or re.fullmatch(_SHA256_RE, expected) is None:
        return {
            "asset": component.asset,
            "package": component.package,
            "version": component.version,
            "status": "unpinned_artifact",
            "verified": False,
        }
    matched = component.artifact_sha256 == expected
    return {
        "asset": component.asset,
        "package": component.package,
        "version": component.version,
        "status": "verified" if matched else "digest_mismatch",
        "verified": matched,
    }


def detect_rapid_supply_chain_churn(
    components: list[SoftwareComponent],
    *,
    window_minutes: int = 120,
    min_revisions: int = 4,
) -> list[dict[str, Any]]:
    """Detect rapid package/updater revision churn (Microsoft Dec 2026 SerDia AOF pattern)."""
    by_pkg: dict[tuple[str, str, str], list[SoftwareComponent]] = {}
    for comp in components:
        by_pkg.setdefault((comp.tenant, comp.asset, comp.package.lower()), []).append(comp)
    alerts: list[dict[str, Any]] = []
    window = timedelta(minutes=window_minutes)
    for (tenant, asset, pkg), items in sorted(by_pkg.items()):
        ordered = sorted(items, key=lambda c: c.deployed_at)
        for i in range(len(ordered)):
            span = [c for c in ordered[i:] if c.deployed_at - ordered[i].deployed_at <= window]
            distinct_hashes = {c.artifact_sha256 for c in span}
            if len(distinct_hashes) >= min_revisions:
                alerts.append({
                    "tenant": tenant,
                    "asset": asset,
                    "package": pkg,
                    "distinct_revisions": len(distinct_hashes),
                    "window_minutes": window_minutes,
                    "signal": "rapid_supply_chain_churn",
                    "category": "suspicious_observation",
                    "effect_authorized": False,
                })
                break
    return alerts


def correlate_exposures(
    *,
    tenant: str,
    components: list[SoftwareComponent],
    advisories: list[TrustedAdvisoryRecord],
    service_accounts: list[ServiceAccountRecord] | None = None,
    cloud_configs: list[CloudConfigObservation] | None = None,
    expected_digests: dict[tuple[str, str, str], str] | None = None,
    remediated_keys: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Correlate validated advisories, artifact provenance, IAM accounts, and cloud configs."""
    if any(c.tenant != tenant for c in components):
        raise ValueError("cross-tenant component inventory rejected")
    sa_list = service_accounts or []
    cc_list = cloud_configs or []
    if any(s.tenant != tenant for s in sa_list) or any(c.tenant != tenant for c in cc_list):
        raise ValueError("cross-tenant identity or cloud observation rejected")

    remediated = remediated_keys or set()
    adv_index: dict[tuple[str, str], list[TrustedAdvisoryRecord]] = {}
    for adv in advisories:
        adv_index.setdefault((adv.ecosystem, adv.package.lower()), []).append(adv)

    findings: list[ExposureFinding] = []
    provenance_checks: list[dict[str, Any]] = []

    for comp in components:
        if expected_digests is not None:
            pv = verify_artifact_provenance(comp, expected_digests)
            provenance_checks.append(pv)
            pin = artifact_digest_pin(comp, expected_digests)
            if pv["status"] == "digest_mismatch" and pin is not None:
                findings.append(ExposureFinding(
                    finding_id=f"prov-{hashlib.sha256(f'{tenant}:{comp.asset}:{comp.package}:{comp.artifact_sha256}'.encode()).hexdigest()[:12]}",
                    tenant=tenant, asset=comp.asset, category="artifact_provenance_mismatch",
                    priority="critical", score=9.8, advisory_id=None,
                    package=comp.package, current_version=comp.version, fixed_version=None,
                    evidence=(f"sha256_mismatch:{comp.package}@{comp.version}",),
                    citations=(exposure_source_ref(comp), exposure_source_ref(pin)),
                ))
        for adv in adv_index.get((comp.ecosystem, comp.package.lower()), ()):
            if comp.version in adv.affected_versions:
                is_rem = (comp.asset, adv.advisory_id) in remediated
                score = min(10.0, adv.severity_score + (1.5 if adv.known_exploited else 0.0))
                prio: Literal["critical", "high", "medium", "low"] = (
                    "critical" if adv.known_exploited or score >= 9.0
                    else "high" if score >= 7.0
                    else "medium" if score >= 4.0
                    else "low"
                )
                findings.append(ExposureFinding(
                    finding_id=f"exp-{hashlib.sha256(f'{tenant}:{comp.asset}:{adv.advisory_id}:{comp.version}'.encode()).hexdigest()[:12]}",
                    tenant=tenant, asset=comp.asset, category="known_vulnerability_exposure",
                    priority=prio, score=round(score, 2), advisory_id=adv.advisory_id,
                    package=comp.package, current_version=comp.version, fixed_version=adv.fixed_version,
                    evidence=(f"feed:{adv.source_feed}", f"kev:{adv.known_exploited}", f"pkg:{comp.package}@{comp.version}"),
                    citations=(exposure_source_ref(comp), exposure_source_ref(adv)),
                    remediation_status="remediated_verified" if is_rem else "open",
                ))

    for sa in sa_list:
        risks: list[str] = []
        if sa.role_scope in ("admin", "cluster_admin") and not sa.mfa_enforced:
            risks.append("privileged_account_without_mfa")
        if sa.key_age_days >= 180:
            risks.append(f"stale_credential_age_{sa.key_age_days}d")
        if risks:
            prio = "critical" if "privileged_account_without_mfa" in risks else "high"
            findings.append(ExposureFinding(
                finding_id=f"iam-{hashlib.sha256(f'{tenant}:{sa.principal_hash}:{sa.asset}'.encode()).hexdigest()[:12]}",
                tenant=tenant, asset=sa.asset, category="identity_posture_risk",
                priority=prio, score=9.2 if prio == "critical" else 7.4,
                advisory_id=None, package=None, current_version=None, fixed_version=None,
                evidence=tuple(risks),
                citations=(exposure_source_ref(sa),),
            ))

    for cc in cc_list:
        risks = []
        if cc.public_exposure and not cc.encryption_enabled:
            risks.append("public_unencrypted_resource")
        if cc.wildcard_iam_policy:
            risks.append("wildcard_iam_policy")
        if not cc.audit_logging_enabled:
            risks.append("audit_logging_disabled")
        if risks:
            prio = "critical" if ("wildcard_iam_policy" in risks or "public_unencrypted_resource" in risks) else "high"
            findings.append(ExposureFinding(
                finding_id=f"cfg-{hashlib.sha256(f'{tenant}:{cc.asset}:{cc.resource_type}'.encode()).hexdigest()[:12]}",
                tenant=tenant, asset=cc.asset, category="cloud_configuration_exposure",
                priority=prio, score=9.0 if prio == "critical" else 7.2,
                advisory_id=None, package=None, current_version=None, fixed_version=None,
                evidence=tuple(risks),
                citations=(exposure_source_ref(cc),),
            ))

    churn_alerts = detect_rapid_supply_chain_churn(components)
    findings.sort(key=lambda f: (-f.score, f.finding_id))
    open_count = sum(1 for f in findings if f.remediation_status == "open")
    remediated_count = sum(1 for f in findings if f.remediation_status != "open")
    return {
        "tenant": tenant,
        "assets_assessed": len({c.asset for c in components} | {s.asset for s in sa_list} | {c.asset for c in cc_list}),
        "total_findings": len(findings),
        "open_findings": open_count,
        "verified_remediated_findings": remediated_count,
        "exposure_reduction_ratio": round(remediated_count / len(findings), 4) if findings else 1.0,
        "priority_counts": dict(Counter(f.priority for f in findings if f.remediation_status == "open")),
        "rapid_churn_alerts": churn_alerts,
        "provenance_checks": provenance_checks,
        "findings": [
            {
                "finding_id": f.finding_id,
                "asset": f.asset,
                "category": f.category,
                "priority": f.priority,
                "score": f.score,
                "advisory_id": f.advisory_id,
                "package": f.package,
                "current_version": f.current_version,
                "fixed_version": f.fixed_version,
                "evidence": list(f.evidence),
                "citations": list(f.citations),
                "remediation_status": f.remediation_status,
                "effect_authorized": False,
            }
            for f in findings
        ],
        "effect_authorized": False,
        "promotion_eligible": False,
    }
