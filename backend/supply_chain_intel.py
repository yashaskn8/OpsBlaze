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
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.agent_evidence_admission import utc_instant
from backend.package_applicability import (
    Applicability,
    package_identity,
    parse_pypi_version,
    pypi_interval_match,
    valid_pypi_name,
)
from backend.vulnerability_intelligence import OsvAffectedRange

_ID_RE = r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$"
_SHA256_RE = r"^[0-9a-f]{64}$"
# Match cardinality is not bounded by record cardinality: avoid quadratic join output.
MAX_ADVISORY_PAIRS = 4096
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

    @model_validator(mode="after")
    def _check_package_identity(self) -> SoftwareComponent:
        if self.ecosystem == "pypi" and not valid_pypi_name(self.package):
            raise ValueError("invalid PyPI distribution name")
        return self


class TrustedAdvisoryRecord(BaseModel):
    """Schema-validated defensive advisory record (CISA KEV / OSV / official vendor)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    advisory_id: str = Field(min_length=6, max_length=64)
    source_feed: Literal["cisa_kev", "osv", "vendor_official"]
    ecosystem: Literal["pypi", "npm", "golang", "deb", "rpm", "container", "binary"]
    package: str = Field(min_length=1, max_length=128)
    affected_versions: tuple[str, ...] = Field(default_factory=tuple, max_length=64)
    pypi_ranges: tuple[OsvAffectedRange, ...] = Field(default_factory=tuple, max_length=64)
    fixed_version: str | None = Field(default=None, max_length=64)
    severity_score: float = Field(ge=0.0, le=10.0)
    known_exploited: bool = False
    published_at: datetime
    source_digest: str = Field(pattern=_SHA256_RE)


    @model_validator(mode="after")
    def _check_applicability_contract(self) -> TrustedAdvisoryRecord:
        if self.ecosystem == "pypi":
            if not valid_pypi_name(self.package):
                raise ValueError("invalid PyPI distribution name")
            if any(parse_pypi_version(version) is None for version in self.affected_versions):
                raise ValueError("invalid explicit PyPI affected version")
        if not self.affected_versions and not self.pypi_ranges:
            raise ValueError("advisory requires explicit versions or bounded PyPI ranges")
        if any(not 0 < len(version) <= 64 for version in self.affected_versions):
            raise ValueError("invalid explicit affected version")
        if self.pypi_ranges and self.ecosystem != "pypi":
            raise ValueError("ordered PyPI ranges require the PyPI ecosystem")
        for rng in self.pypi_ranges:
            if pypi_interval_match("1", rng.introduced, rng.fixed, rng.last_affected) == "unknown":
                raise ValueError("invalid or unsupported PyPI advisory range")
        return self


def advisory_applicability(component: SoftwareComponent, advisory: TrustedAdvisoryRecord) -> Applicability:
    if component.ecosystem != advisory.ecosystem:
        return "not_affected"
    if component.ecosystem == "pypi" and not (
            valid_pypi_name(component.package) and valid_pypi_name(advisory.package)):
        return "unknown"
    if package_identity(component.ecosystem, component.package) != package_identity(advisory.ecosystem, advisory.package):
        return "not_affected"
    # Unzoned input may cross the typed admission boundary to be counted and
    # quarantined, but it cannot support direct applicability either.
    if utc_instant(advisory.published_at) is None:
        return "unknown"
    if component.ecosystem != "pypi":
        return "affected" if component.version in advisory.affected_versions else "not_affected"
    version = parse_pypi_version(component.version)
    if version is None:
        return "unknown"
    if any(version == parse_pypi_version(v) for v in advisory.affected_versions):
        return "affected"
    if version.local is not None:
        return "unknown"
    results = {pypi_interval_match(component.version, r.introduced, r.fixed, r.last_affected)
               for r in advisory.pypi_ranges}
    if "affected" in results:
        return "affected"
    if "unknown" in results or any(parse_pypi_version(v) is None for v in advisory.affected_versions):
        return "unknown"
    return "not_affected"


def advisory_pair_count(components: list[SoftwareComponent], advisories: list[TrustedAdvisoryRecord]) -> int:
    available = Counter(package_identity(c.ecosystem, c.package) for c in components)
    return sum(available[package_identity(a.ecosystem, a.package)] for a in advisories)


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
    if isinstance(source, TrustedAdvisoryRecord) and not source.pypi_ranges:
        body.pop("pypi_ranges", None)  # Preserve the existing record digest format.
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return f"exposure_record:{type(source).__name__}:{digest}"


_Record = TypeVar("_Record", bound=ExposureSource)


def unique_exposure_records(records: list[_Record]) -> list[_Record]:
    """One record per exact bound representation, in reproducible order."""
    by_ref = {exposure_source_ref(record): record for record in records}
    return [by_ref[ref] for ref in sorted(by_ref)]


def advisory_identity(record: TrustedAdvisoryRecord) -> tuple[str, str, str, str]:
    return (record.source_feed, record.advisory_id, *package_identity(record.ecosystem, record.package))


def _advisory_semantics(record: TrustedAdvisoryRecord) -> tuple[Any, ...]:
    # One typed native record contains the admitted package-specific coverage.
    # Transport digests, ordering and equivalent package spelling alone do not
    # create a conflicting applicability or priority claim.
    def version(value: str | None) -> Any:
        if value is None:
            return None
        parsed = parse_pypi_version(value) if record.ecosystem == "pypi" else None
        # The tagged representation distinguishes invalid literals from valid
        # normalized versions and avoids ordering incomparable values.
        return (1, parsed) if parsed is not None else (0, value)

    intervals = frozenset(
        (None if rng.introduced == "0" else version(rng.introduced),
         version(rng.fixed), version(rng.last_affected))
        for rng in record.pypi_ranges
    )
    return (
        frozenset(version(v) for v in record.affected_versions), intervals,
        version(record.fixed_version), record.severity_score, record.known_exploited,
        utc_instant(record.published_at),
    )


def admit_trusted_advisories(
    records: list[TrustedAdvisoryRecord],
) -> tuple[list[TrustedAdvisoryRecord], dict[tuple[str, str, str, str], tuple[TrustedAdvisoryRecord, ...]]]:
    """Reconcile immutable publisher identities before a native exposure claim.

    No verified revision sequence is present. Conflicting typed copies therefore
    cannot acquire authority merely by arriving later or by matching individually.
    Raw self-digest hints must never be passed into this typed custody function.
    """
    groups: dict[tuple[str, str, str, str], list[TrustedAdvisoryRecord]] = {}
    for record in unique_exposure_records(records):
        groups.setdefault(advisory_identity(record), []).append(record)
    admitted: list[TrustedAdvisoryRecord] = []
    conflicts: dict[tuple[str, str, str, str], tuple[TrustedAdvisoryRecord, ...]] = {}
    for key, copies in sorted(groups.items()):
        if len({_advisory_semantics(record) for record in copies}) > 1:
            conflicts[key] = tuple(copies)
        else:
            admitted.append(copies[0])
    return admitted, conflicts


def advisory_conflict_receipts(
    conflicts: dict[tuple[str, str, str, str], tuple[TrustedAdvisoryRecord, ...]],
) -> list[dict[str, Any]]:
    return [{"source_feed": feed, "advisory_id": advisory_id, "ecosystem": ecosystem, "package": package,
             "record_count": len(copies), "references": [exposure_source_ref(r) for r in copies]}
            for (feed, advisory_id, ecosystem, package), copies in sorted(conflicts.items())]


class PreparedDigestManifest:
    """Normalize trusted pin keys once, quarantining ambiguous canonical identities."""
    def __init__(self, expected: dict[tuple[str, str, str], str] | None) -> None:
        self._pins: dict[tuple[str, str, str], str | None] = {}
        for key, value in (expected or {}).items():
            if (not isinstance(key, tuple) or len(key) != 3 or not all(isinstance(part, str) for part in key)):
                raise ValueError("invalid artifact digest key")
            if key[0] == "pypi" and (not valid_pypi_name(key[1]) or parse_pypi_version(key[2]) is None):
                continue
            canonical = (*package_identity(key[0], key[1]), key[2])
            valid = value if isinstance(value, str) and re.fullmatch(_SHA256_RE, value) else None
            if canonical in self._pins and self._pins[canonical] != valid:
                self._pins[canonical] = None
            else:
                self._pins[canonical] = valid

    def pin(self, component: SoftwareComponent) -> ArtifactDigestPin | None:
        if component.ecosystem == "pypi" and (not valid_pypi_name(component.package)
                                             or parse_pypi_version(component.version) is None):
            return None
        key = (*package_identity(component.ecosystem, component.package), component.version)
        value = self._pins.get(key)
        return ArtifactDigestPin(*key, value) if value is not None else None


def artifact_digest_pin(component: SoftwareComponent, expected_digests: dict[tuple[str, str, str], str] | PreparedDigestManifest | None) -> ArtifactDigestPin | None:
    manifest = expected_digests if isinstance(expected_digests, PreparedDigestManifest) else PreparedDigestManifest(expected_digests)
    return manifest.pin(component)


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
        if advisory is None:
            return False
        # The verifier sees the complete authoritative roster, including a
        # disputed copy omitted by a producer. Recomputing only the cited
        # favorable record would silently bless conflicting publisher data.
        _, conflicts = admit_trusted_advisories([
            r for ref, r in authoritative_sources.items()
            if isinstance(r, TrustedAdvisoryRecord) and exposure_source_ref(r) == ref
        ])
        return bool(advisory_identity(advisory) not in conflicts
                    and advisory_applicability(primary, advisory) == "affected"
                    and observation.get("advisory_id") == advisory.advisory_id
                    and (primary.asset, advisory.advisory_id) not in (remediated_keys or ())
                    and observation.get("package") == primary.package
                    and observation.get("current_version") == primary.version
                    and observation.get("fixed_version") == advisory.fixed_version)
    if category == "artifact_provenance_mismatch" and isinstance(primary, SoftwareComponent) and len(records) == 2:
        pin = next((r for r in records if isinstance(r, ArtifactDigestPin)), None)
        return bool(pin and (pin.ecosystem, pin.package, pin.version) == (*package_identity(primary.ecosystem, primary.package), primary.version)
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
    remediation_status: Literal["open", "mitigated_verified", "remediated_verified", "verification_required"] = "open"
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
    ranges = raw.get("pypi_ranges")
    if isinstance(ranges, list):
        raw = {**raw, "pypi_ranges": tuple(ranges)}
    pub = raw.get("published_at")
    if isinstance(pub, str):
        parsed = datetime.fromisoformat(pub)
        if parsed.tzinfo is None:
            raise ValueError("published_at must be timezone-aware UTC")
        raw = {**raw, "published_at": parsed.astimezone(UTC)}
    return TrustedAdvisoryRecord.model_validate(raw)


def verify_artifact_provenance(
    component: SoftwareComponent,
    expected_digests: dict[tuple[str, str, str], str] | PreparedDigestManifest,
) -> dict[str, Any]:
    """Verify component SHA-256 against pinned release digest manifest."""
    pin = artifact_digest_pin(component, expected_digests)
    if pin is None:
        return {
            "asset": component.asset,
            "package": component.package,
            "version": component.version,
            "status": "unpinned_artifact",
            "verified": False,
        }
    matched = component.artifact_sha256 == pin.expected_sha256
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
    if (type(window_minutes) is not int or type(min_revisions) is not int
            or not 1 <= window_minutes <= 1440 or not 2 <= min_revisions <= 1000):
        raise ValueError("invalid churn assessment window or revision count")
    by_pkg: dict[tuple[str, str, str, str], list[SoftwareComponent]] = {}
    for comp in components:
        if utc_instant(comp.deployed_at) is None:
            raise ValueError("churn evidence must have a timezone-aware deployment time")
        by_pkg.setdefault((comp.tenant, comp.asset, *package_identity(comp.ecosystem, comp.package)), []).append(comp)
    alerts: list[dict[str, Any]] = []
    window = timedelta(minutes=window_minutes)
    for (tenant, asset, ecosystem, pkg), items in sorted(by_pkg.items()):
        ordered = sorted(items, key=lambda c: (c.deployed_at, c.artifact_sha256, exposure_source_ref(c)))
        counts: Counter[str] = Counter()
        right = 0
        for left, comp in enumerate(ordered):
            while right < len(ordered) and ordered[right].deployed_at - comp.deployed_at <= window:
                counts[ordered[right].artifact_sha256] += 1
                right += 1
            if len(counts) >= min_revisions:
                # Preserve the earliest qualifying complete window, rather than
                # artificially reducing its distinct-revision count to the threshold.
                by_digest = {record.artifact_sha256: exposure_source_ref(record)
                             for record in ordered[left:right]}
                alerts.append({
                    "tenant": tenant, "asset": asset, "ecosystem": ecosystem, "package": pkg,
                    "distinct_revisions": len(counts), "window_minutes": window_minutes,
                    "signal": "rapid_supply_chain_churn", "category": "suspicious_observation",
                    "citations": sorted(by_digest.values()), "effect_authorized": False,
                })
                break
            counts[comp.artifact_sha256] -= 1
            if not counts[comp.artifact_sha256]:
                del counts[comp.artifact_sha256]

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

    # Duplicate transport deliveries are not extra independent findings.
    components = unique_exposure_records(components)
    submitted_advisories = unique_exposure_records(advisories)
    advisories, conflicts = admit_trusted_advisories(submitted_advisories)
    sa_list = unique_exposure_records(sa_list)
    cc_list = unique_exposure_records(cc_list)
    remediated = remediated_keys or set()
    pair_count = advisory_pair_count(components, submitted_advisories)
    join_omitted = pair_count > MAX_ADVISORY_PAIRS
    adv_index: dict[tuple[str, str], list[TrustedAdvisoryRecord]] = {}
    for adv in advisories:
        adv_index.setdefault(package_identity(adv.ecosystem, adv.package), []).append(adv)

    conflicts_by_pkg: dict[tuple[str, str], list[tuple[str, tuple[TrustedAdvisoryRecord, ...]]]] = {}
    for (_, advisory_id, ecosystem, package), copies in conflicts.items():
        conflicts_by_pkg.setdefault((ecosystem, package), []).append((advisory_id, copies))

    digest_manifest = PreparedDigestManifest(expected_digests)
    findings: list[ExposureFinding] = []
    provenance_checks: list[dict[str, Any]] = []
    unresolved_applicability: list[dict[str, Any]] = []

    for comp in components:
        if expected_digests is not None:
            pv = verify_artifact_provenance(comp, digest_manifest)
            provenance_checks.append(pv)
            pin = artifact_digest_pin(comp, digest_manifest)
            if pv["status"] == "digest_mismatch" and pin is not None:
                findings.append(ExposureFinding(
                    finding_id=f"prov-{hashlib.sha256(f'{tenant}:{comp.asset}:{comp.package}:{comp.artifact_sha256}'.encode()).hexdigest()[:12]}",
                    tenant=tenant, asset=comp.asset, category="artifact_provenance_mismatch",
                    priority="critical", score=9.8, advisory_id=None,
                    package=comp.package, current_version=comp.version, fixed_version=None,
                    evidence=(f"sha256_mismatch:{comp.package}@{comp.version}",),
                    citations=(exposure_source_ref(comp), exposure_source_ref(pin)),
                ))
        if not join_omitted:
            for advisory_id, copies in conflicts_by_pkg.get(package_identity(comp.ecosystem, comp.package), ()):
                unresolved_applicability.append({
                    "asset": comp.asset, "advisory_id": advisory_id,
                    "reason": "conflicting_publisher_advisory_identity",
                    "citations": [exposure_source_ref(comp), *(exposure_source_ref(a) for a in copies)],
                })
        for adv in (() if join_omitted else adv_index.get(package_identity(comp.ecosystem, comp.package), ())):
            state = advisory_applicability(comp, adv)
            if state == "unknown":
                unresolved_applicability.append({"asset": comp.asset, "advisory_id": adv.advisory_id,
                                                 "citations": [exposure_source_ref(comp), exposure_source_ref(adv)]})
            if state == "affected":
                is_rem = (comp.asset, adv.advisory_id) in remediated
                score = min(10.0, adv.severity_score + (1.5 if adv.known_exploited else 0.0))
                prio: Literal["critical", "high", "medium", "low"] = (
                    "critical" if adv.known_exploited or score >= 9.0
                    else "high" if score >= 7.0
                    else "medium" if score >= 4.0
                    else "low"
                )
                findings.append(ExposureFinding(
                    finding_id=f"exp-{hashlib.sha256((exposure_source_ref(comp) + exposure_source_ref(adv)).encode()).hexdigest()[:24]}",
                    tenant=tenant, asset=comp.asset, category="known_vulnerability_exposure",
                    priority=prio, score=round(score, 2), advisory_id=adv.advisory_id,
                    package=comp.package, current_version=comp.version, fixed_version=adv.fixed_version,
                    evidence=(f"feed:{adv.source_feed}", f"kev:{adv.known_exploited}", f"pkg:{comp.package}@{comp.version}"),
                    citations=(exposure_source_ref(comp), exposure_source_ref(adv)),
                    # A claimed historical remediation key is not a current
                    # corrected artifact receipt. The current inventory still
                    # matches the affected package. Do not declare closure or
                    # automatically bypass the existing recommendation gate.
                    remediation_status="verification_required" if is_rem else "open",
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
    remediated_count = sum(1 for f in findings if f.remediation_status in ("mitigated_verified", "remediated_verified"))
    disputed_remediation = [
        {"asset": f.asset, "advisory_id": f.advisory_id, "finding_id": f.finding_id,
         "reason": "asserted_remediation_conflicts_with_current_affected_inventory",
         "citations": list(f.citations)}
        for f in findings if f.remediation_status == "verification_required"
    ]
    return {
        "tenant": tenant,
        "assets_assessed": len({c.asset for c in components} | {s.asset for s in sa_list} | {c.asset for c in cc_list}),
        "total_findings": len(findings),
        "open_findings": open_count,
        "verified_remediated_findings": remediated_count,
        "unresolved_remediation_findings": len(disputed_remediation),
        "remediation_conflicts": disputed_remediation,
        # This is a current-inventory correlation, not an independently
        # attested before/after baseline or verified response outcome. A
        # zero-denominator ratio is undefined, never 100% improvement.
        "remediation_verification_complete": False,
        "exposure_reduction_ratio": round(remediated_count / len(findings), 4) if findings else None,
        "verified_exposure_reduction_ratio": None,
        "exposure_reduction_qualification": {
            "status": "descriptive_only_no_independent_baseline" if findings else "undefined_no_admitted_findings",
            "scope": "native_current_inventory_findings",
            "denominator_count": len(findings),
            "verified_numerator_count": remediated_count,
            "arithmetic_ratio_defined": bool(findings),
            "independent_baseline_available": False,
            "independent_verification_receipt_available": False,
            "qualified": False,
        },
        "priority_counts": dict(Counter(f.priority for f in findings if f.remediation_status == "open")),
        "rapid_churn_alerts": churn_alerts,
        "unresolved_applicability": unresolved_applicability,
        "conflicting_advisory_identities": advisory_conflict_receipts(conflicts),
        "advisory_join": {"candidate_pairs": pair_count, "limit": MAX_ADVISORY_PAIRS,
                          "status": "abstained_budget" if join_omitted else "assessed" if components and advisories else "missing_counterpart"},
        "advisory_applicability_complete": bool(components and advisories) and not join_omitted and not unresolved_applicability,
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
