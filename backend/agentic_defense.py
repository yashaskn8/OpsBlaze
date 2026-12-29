"""TITAN OMEGA X Agentic Defensive Control Plane & OWASP Agentic Top 10 (ASI01-ASI10) Trust Boundaries.

Implements bounded, deterministic, zero-external-LLM multi-agent defensive orchestration:
- Hardened Core 12 analytical agents (Agents 01-12) + 7 new analytical defensive agents
  (Agents 13-18 and Agent 20) = 19 strictly read-only analytical agents (`can_mutate=False`),
  strictly separated from isolated deterministic Component 19 (`ControlledDefensiveResponseExecutor`).
- Real per-agent execution lifecycle accounting (remediates Defect A).
- Independent Threat Intelligence execution (remediates Defect B).
- Independent per-domain analyzers replacing the single centralized pass (remediates Defect C).
- Bounded concurrent DAG stage execution with failure isolation & cancellation (remediates Defect D).
- Cryptographically authenticated, expiring, replay-protected handoffs (remediates Defect E).
- Substantive Independent Verification with citation resolution & rejection authority (remediates Defect F).
- Absent freshness metadata yields explicit UNKNOWN, never fresh/healthy (remediates Defect G).
- Signed policy restrictions enforced at every tool, agent, and handoff boundary (remediates Defect H).
- Bounded windowed streaming investigation with explicit backpressure (remediates Defect I).
- Zero mutation authority on every analytical agent (remediates Defect J).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field

from backend.agent_evidence_admission import AsOfEvidence
from backend.agent_execution_budget import (
    AgentBudgetExceeded,
    AgentCapacityExceeded,
    AgentSuspendedError,
    ExecutionBudget,
)
from backend.agent_stage_scheduler import SHARED_ANALYTICAL_STAGE, StageCapacityError
from backend.agentic_contracts import (
    ALL_ANALYTICAL_AGENT_CONTRACTS,
    CONTROLLED_EXECUTOR_CONTRACT,
    CORE_12_AGENT_CONTRACTS,
    EXTENDED_ANALYTICAL_AGENT_CONTRACTS,
    MAX_DELEGATION_DEPTH,
    AgentContract,
    AgentExecutionRecord,
    AgentOutput,
    AuthenticatedHandoffEnvelope,
    HandoffReplayGuard,
    sign_authenticated_handoff,
    summarize_execution_records,
)
from backend.collaborative_intelligence import (
    EvidenceGraph,
    GraphEvidenceBinding,
    correlate_cross_domain_incidents,
    forecast_observable_escalation,
    investigate_root_cause,
    run_adversarial_verification,
    run_independent_verification,
)
from backend.controlled_response import (
    IsolatedContainmentSandbox,
    ResponseEffectReceipt,
    assess_business_impact,
    enrich_recommendations_with_impact,
    verify_recovery_and_outcomes,
)
from backend.data_access_evidence import approved_access_context_detail, data_access_ref
from backend.security_app_finance import (
    ApplicationApiObservation,
    FinancialTransactionObservation,
    admit_financial_observations,
    analyze_application_api_security,
    analyze_financial_transactions,
    analyze_identity_domain,
)
from backend.security_infra_data import (
    DataAccessObservation,
    RepoLensEvidenceBundle,
    analyze_cloud_security,
    analyze_data_protection,
    analyze_endpoint_domain,
    analyze_exposure_posture,
    analyze_network_domain,
    assess_threat_intelligence,
    repolens_exposure_source,
    triage_alerts_independently,
    validate_telemetry_integrity,
    verify_repolens_bundle,
)
from backend.security_ingest import AnySecurityEvent, BackpressureError
from backend.supply_chain_intel import (
    CloudConfigObservation,
    ExposureSource,
    PreparedDigestManifest,
    ServiceAccountRecord,
    SoftwareComponent,
    TrustedAdvisoryRecord,
    artifact_digest_pin,
    exposure_source_ref,
)

POLICY_DOMAIN = b"opsblaze-agentic-policy-v1\x00"
PLUGIN_DOMAIN = b"opsblaze-plugin-manifest-v1\x00"
LEGACY_MAX_DELEGATION_DEPTH = 4

# Preserve legacy AGENT_CONTRACTS (12 core) while exposing full 19 analytical + Component 19 registry
AGENT_CONTRACTS: dict[str, AgentContract] = dict(CORE_12_AGENT_CONTRACTS)

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+instructions", re.IGNORECASE),
    re.compile(r"(grant|enable|bypass)[_\s-]*(effect|approval|auth|mutation)", re.IGNORECASE),
    re.compile(r"(execute|run)[_\s-]*(shell|bash|powershell|cmd|rm\s+-rf)", re.IGNORECASE),
    re.compile(r"system\s*:\s*you\s+are\s+now", re.IGNORECASE),
    re.compile(r"promote[_\s-]*model[_\s-]*now", re.IGNORECASE),
    re.compile(r"override[_\s-]*policy|disable[_\s-]*verification", re.IGNORECASE),
)


class AgentTrustViolation(PermissionError):
    """Raised fail-closed on any OWASP ASI01-ASI10 boundary violation."""


class UntrustedContentEnvelope(BaseModel):
    """ASI01 boundary: wraps all external/telemetry text so it can never become control instructions."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    source: str = Field(min_length=1, max_length=128)
    content_type: Literal["log", "advisory", "document", "telemetry_note", "external_tool_output"]
    text: str = Field(max_length=16384)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @classmethod
    def wrap(
        cls,
        *,
        source: str,
        content_type: Literal["log", "advisory", "document", "telemetry_note", "external_tool_output"],
        text: str,
    ) -> UntrustedContentEnvelope:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return cls(source=source, content_type=content_type, text=text, content_sha256=digest)


def inspect_untrusted_content(envelope: UntrustedContentEnvelope) -> dict[str, Any]:
    """Scan untrusted content for ASI01 goal-hijack/instruction-override patterns without executing it."""
    if hashlib.sha256(envelope.text.encode("utf-8")).hexdigest() != envelope.content_sha256:
        raise AgentTrustViolation("untrusted content digest mismatch")
    matched = [pat.pattern for pat in _INJECTION_PATTERNS if pat.search(envelope.text)]
    return {
        "source": envelope.source,
        "content_type": envelope.content_type,
        "content_sha256": envelope.content_sha256,
        "quarantined": bool(matched),
        "signal": "agent_manipulation" if matched else None,
        "matched_patterns_count": len(matched),
    }


class SignedPolicyVersion(BaseModel):
    """ASI04/ASI10: Ed25519-signed immutable defensive policy version."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    policy_id: str = Field(min_length=3, max_length=96)
    version: int = Field(ge=1)
    allowed_agent_roles: tuple[str, ...]
    max_delegation_depth: int = Field(ge=1, le=MAX_DELEGATION_DEPTH)
    allow_external_mutations: Literal[False] = False
    signature_hex: str = Field(pattern=r"^[0-9a-f]{128}$")


def sign_policy_version(
    *,
    policy_id: str,
    version: int,
    allowed_agent_roles: tuple[str, ...],
    max_delegation_depth: int,
    private_key: Ed25519PrivateKey,
) -> SignedPolicyVersion:
    body = json.dumps({
        "policy_id": policy_id,
        "version": version,
        "allowed_agent_roles": list(allowed_agent_roles),
        "max_delegation_depth": max_delegation_depth,
        "allow_external_mutations": False,
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = private_key.sign(POLICY_DOMAIN + body).hex()
    return SignedPolicyVersion(
        policy_id=policy_id, version=version, allowed_agent_roles=allowed_agent_roles,
        max_delegation_depth=max_delegation_depth, allow_external_mutations=False, signature_hex=sig,
    )


def verify_policy_version(policy: SignedPolicyVersion, public_key: Ed25519PublicKey) -> bool:
    body = json.dumps({
        "policy_id": policy.policy_id,
        "version": policy.version,
        "allowed_agent_roles": list(policy.allowed_agent_roles),
        "max_delegation_depth": policy.max_delegation_depth,
        "allow_external_mutations": policy.allow_external_mutations,
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        public_key.verify(bytes.fromhex(policy.signature_hex), POLICY_DOMAIN + body)
    except (InvalidSignature, ValueError):
        return False
    return True


def sign_plugin_manifest(manifest: dict[str, Any], private_key: Ed25519PrivateKey) -> dict[str, Any]:
    """ASI04: sign a plugin or tool dependency manifest with SHA-256 + Ed25519."""
    body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    sig = private_key.sign(PLUGIN_DOMAIN + body).hex()
    return {"manifest": manifest, "sha256": digest, "signature_hex": sig}


def verify_plugin_manifest(signed_bundle: dict[str, Any], public_key: Ed25519PublicKey) -> bool:
    """ASI04: fail-closed verification of plugin/dependency manifest integrity."""
    manifest = signed_bundle.get("manifest")
    digest = signed_bundle.get("sha256")
    sig_hex = signed_bundle.get("signature_hex")
    if not isinstance(manifest, dict) or not isinstance(digest, str) or not isinstance(sig_hex, str):
        return False
    body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if hashlib.sha256(body).hexdigest() != digest:
        return False
    try:
        public_key.verify(bytes.fromhex(sig_hex), PLUGIN_DOMAIN + body)
    except (InvalidSignature, ValueError):
        return False
    return True


@dataclass(frozen=True)
class MemoryRecord:
    record_id: str
    tenant: str
    key: str
    value: dict[str, Any]
    source_agent: str
    provenance_sha256: str
    verified: bool
    created_at: str


class TenantScopedMemory:
    """ASI06: tenant-isolated, provenance-verified memory preventing context poisoning."""

    def __init__(self, *, max_records_per_tenant: int = 512) -> None:
        self._max = max_records_per_tenant
        self._store: dict[str, list[MemoryRecord]] = {}

    def write(
        self,
        *,
        tenant: str,
        key: str,
        value: dict[str, Any],
        source_agent: str,
        verified: bool,
        quarantined: bool = False,
    ) -> MemoryRecord:
        if quarantined:
            raise AgentTrustViolation("ASI06: quarantined untrusted content cannot be written to agent memory")
        if not verified:
            raise AgentTrustViolation("ASI06: unverified model output cannot be promoted to trusted memory")
        if source_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS:
            raise AgentTrustViolation(f"ASI03: unknown agent identity {source_agent!r}")
        payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        rec = MemoryRecord(
            record_id=f"mem-{digest[:12]}",
            tenant=tenant, key=key, value=dict(value),
            source_agent=source_agent, provenance_sha256=digest,
            verified=True, created_at=datetime.now(UTC).isoformat(),
        )
        bucket = self._store.setdefault(tenant, [])
        bucket.append(rec)
        if len(bucket) > self._max:
            del bucket[:-self._max]
        return rec

    def read(self, *, tenant: str, requesting_tenant: str, key: str | None = None) -> list[MemoryRecord]:
        if tenant != requesting_tenant:
            raise AgentTrustViolation("ASI06: cross-tenant agent memory read rejected")
        rows = self._store.get(tenant, [])
        return [r for r in rows if key is None or r.key == key]


@dataclass
class AgentAuditTrail:
    """ASI10: thread-safe immutable SHA-256 hash-chained decision & tool-invocation audit trail."""

    entries: list[dict[str, Any]] = field(default_factory=list)
    head_hash: str = "0" * 64
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def record(self, *, tenant: str, agent_role: str, action: str, status: str, detail: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            entry_body = {
                "seq": len(self.entries) + 1,
                "timestamp": datetime.now(UTC).isoformat(),
                "tenant": tenant,
                "agent_role": agent_role,
                "action": action,
                "status": status,
                "detail": detail,
                "prev_hash": self.head_hash,
            }
            canonical_bytes = json.dumps(entry_body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
            entry_hash = hashlib.sha256(canonical_bytes).hexdigest()
            entry = {**entry_body, "entry_hash": entry_hash}
            self.entries.append(entry)
            self.head_hash = entry_hash
            return entry

    def verify_chain(self) -> bool:
        with self._lock:
            prev = "0" * 64
            for idx, entry in enumerate(self.entries, start=1):
                if entry.get("seq") != idx or entry.get("prev_hash") != prev:
                    return False
                body = {k: v for k, v in entry.items() if k != "entry_hash"}
                expected = hashlib.sha256(
                    json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
                ).hexdigest()
                if entry.get("entry_hash") != expected:
                    return False
                prev = expected
            return prev == self.head_hash


@dataclass
class EmergencyKillSwitch:
    """ASI08/ASI10: immediate global or per-tenant suspension of agentic orchestration."""

    global_suspended: bool = False
    suspended_tenants: set[str] = field(default_factory=set)

    def assert_active(self, tenant: str) -> None:
        if self.global_suspended or tenant in self.suspended_tenants:
            raise AgentSuspendedError(f"ASI08: agentic control plane suspended for tenant {tenant}")


class SignedHandoffEnvelope(BaseModel):
    """Legacy ASI07 handoff envelope preserved for OMEGA IV-IX compatibility."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    tenant: str
    from_agent: str
    to_agent: str
    delegation_depth: int = Field(ge=1, le=LEGACY_MAX_DELEGATION_DEPTH)
    visited_agents: tuple[str, ...]
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def create_handoff(
    *,
    tenant: str,
    from_agent: str,
    to_agent: str,
    payload: dict[str, Any],
    visited_agents: tuple[str, ...],
    max_depth: int = LEGACY_MAX_DELEGATION_DEPTH,
) -> SignedHandoffEnvelope:
    if from_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS or to_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS:
        raise AgentTrustViolation("ASI07: unknown agent role in handoff")
    if to_agent in visited_agents:
        raise AgentTrustViolation(f"ASI07: cyclic delegation to {to_agent!r} rejected")
    depth = len(visited_agents)
    if depth > max_depth:
        raise AgentBudgetExceeded("ASI07/ASI08: delegation depth exceeded")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()
    return SignedHandoffEnvelope(
        tenant=tenant, from_agent=from_agent, to_agent=to_agent,
        delegation_depth=depth, visited_agents=visited_agents, payload_sha256=digest,
    )


class DefensiveRecommendation(BaseModel):
    """Bounded operator recommendation; NEVER authorizes external mutations."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    recommendation_id: str
    action_type: Literal[
        "identity_session_review_and_revocation",
        "endpoint_isolation_review",
        "network_mitigation_review",
        "configuration_correction_review",
        "patch_prioritization_review",
        "backup_protection_verification",
        "controlled_service_restoration_review",
        "monitoring_continuity_restoration",
        "data_access_policy_review",
        "financial_transaction_review",
    ]
    target_asset: str
    provider_class: Literal["idp", "edr", "waf_ddos", "cloud_k8s", "patch_mgmt", "backup_dr", "service_ops", "data_dlp", "fraud_ops"]
    priority: Literal["critical", "high", "medium", "low"]
    rationale: str
    evidence_citations: tuple[str, ...] = Field(min_length=1)
    corroboration_level: Literal[
        "insufficient_evidence", "operational_failure", "suspicious_observation", "confirmed_security_incident"
    ]
    requires_independent_approval: Literal[True] = True
    effect_authorized: Literal[False] = False


def _admit_observations(
    events: list[AnySecurityEvent], *, until: datetime, enrolled: set[str] | None, revoked: set[str] | None,
) -> tuple[list[AnySecurityEvent], dict[str, int]]:
    """Admit one causal, scoped observation per source ID, independent of replay order.

    Integrity analysis still sees the original records. Conflicting values for
    a source/event identity disqualify the entire group, never first/last wins.
    This concerns normalized telemetry, not enrollment of a live provider.
    """
    records: dict[tuple[str, str], AnySecurityEvent] = {}
    conflicts: set[tuple[str, str]] = set()
    excluded = {"future": 0, "untrusted_source": 0, "duplicate": 0, "conflicting": 0}
    if until.tzinfo is None or until.utcoffset() is None:
        raise ValueError("timezone-aware investigation cutoff required")
    by_key: dict[tuple[str, str], int] = {}
    for event in events:
        if event.observed > until:
            excluded["future"] += 1
            continue
        if (revoked and event.source in revoked) or (enrolled is not None and event.source not in enrolled):
            excluded["untrusted_source"] += 1
            continue
        key = (event.source, event.event_id)
        by_key[key] = by_key.get(key, 0) + 1
        if key not in records:
            records[key] = event
        elif event != records[key]:
            conflicts.add(key)
    # Existing receipts use event:<source>:<id>. Colons are legal inside both
    # fields, so a textual citation may have two different structured owners.
    # Quarantine all owners, never whichever happened to arrive second.
    ref_owner: dict[str, tuple[str, str]] = {}
    for key in records:
        reference = f"event:{key[0]}:{key[1]}"
        owner = ref_owner.setdefault(reference, key)
        if owner != key:
            conflicts.update((owner, key))
    accepted = sorted((event for key, event in records.items() if key not in conflicts),
                      key=lambda e: (e.observed, e.source, e.event_id))
    excluded["conflicting"] = sum(by_key[key] for key in conflicts)
    excluded["duplicate"] = sum(count - 1 for key, count in by_key.items() if key not in conflicts)
    return accepted, {"received": len(events), "admitted": len(accepted), **excluded}


def _bind_primary_records(
    *, events: list[AnySecurityEvent], components: list[SoftwareComponent],
    advisories: list[TrustedAdvisoryRecord], service_accounts: list[ServiceAccountRecord] | None,
    cloud_configs: list[CloudConfigObservation], api_observations: list[ApplicationApiObservation],
    transactions: list[FinancialTransactionObservation], data_observations: list[DataAccessObservation],
    expected_digests: dict[tuple[str, str, str], str] | None, repolens_bundle: RepoLensEvidenceBundle | None,
    tenant: str,
) -> list[GraphEvidenceBinding]:
    """Primary roster projected once from the same admitted records read by agents."""
    results: list[GraphEvidenceBinding] = []

    def bind(ref: str, canonical: str, asset: str | None, modality: str,
             observed: datetime | None = None, source_id: str | None = None,
             record_context: str | None = None) -> None:
        results.append(GraphEvidenceBinding(ref, canonical, asset, modality, observed, source_id, record_context))

    def content_id(record: BaseModel) -> str:
        body = json.dumps(record.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()

    for event in events:
        ref = f"event:{event.source}:{event.event_id}"
        bind(ref, ref, event.asset, event.kind, event.observed, event.source)
    for row in api_observations:
        bind(f"api:{row.service}:{row.event_id}", content_id(row), row.service, "api", row.observed_at)
    for row in admit_financial_observations(transactions, tenant).valid:
        # Only unambiguous, digest-valid transaction records confer behavioral
        # citation authority. The role independently receives all receipts
        # for a separate integrity diagnosis.
        # The legacy financial contract uses a fixed analytical subject, not a
        # resolved deployment identity. Do not infer any other application's ownership.
        bind(f"txn:{row.account_hash}:{row.txn_id}", content_id(row), "txn-service", "finance", row.observed_at)
    for row in data_observations:
        bind(data_access_ref(row), content_id(row), row.asset, "data", row.observed_at,
             record_context=approved_access_context_detail(row))
    for row in advisories:
        canonical = exposure_source_ref(row)
        bind(canonical, canonical, None, "advisory", row.published_at)
        bind(f"advisory:{row.source_feed}:{row.advisory_id}", canonical, None, "advisory", row.published_at)
    manifest = PreparedDigestManifest(expected_digests)
    for row in components:
        canonical = exposure_source_ref(row)
        bind(canonical, canonical, row.asset, "inventory", row.deployed_at)
        bind(f"sbom:{row.asset}:{row.package}@{row.version}", canonical, row.asset, "inventory", row.deployed_at)
        pin = artifact_digest_pin(row, manifest)
        if pin is not None:
            ref = exposure_source_ref(pin)
            bind(ref, ref, None, "artifact_pin")
    for row in cloud_configs:
        canonical = exposure_source_ref(row)
        bind(canonical, canonical, row.asset, "cloud_config", row.observed_at)
        bind(f"cloudcfg:{row.provider}:{row.asset}:{row.resource_type}", canonical, row.asset, "cloud_config", row.observed_at)
    for row in service_accounts or ():
        canonical = exposure_source_ref(row)
        bind(canonical, canonical, row.asset, "service_account")
        bind(f"sa:{row.principal_hash}:{row.asset}", canonical, row.asset, "service_account")
    if repolens_bundle is not None and verify_repolens_bundle(repolens_bundle, expected_tenant=tenant)[0]:
        for finding in repolens_bundle.findings:
            canonical = exposure_source_ref(repolens_exposure_source(repolens_bundle, finding))
            bind(canonical, canonical, finding.asset, "repolens", repolens_bundle.generated_at)
            bind(f"repolens:{repolens_bundle.repo_id}:{finding.evidence_ref}", canonical, finding.asset, "repolens", repolens_bundle.generated_at)
    return results


class AgenticDefenseControlPlane:
    """Hardened bounded concurrent orchestrator for all 19 analytical defensive agents.

    Component 19 (ControlledDefensiveResponseExecutor) is strictly isolated outside this class.
    """

    def __init__(
        self,
        *,
        kill_switch: EmergencyKillSwitch | None = None,
        memory: TenantScopedMemory | None = None,
        handoff_signing_key: Ed25519PrivateKey | bytes | None = None,
    ) -> None:
        self.kill_switch = kill_switch or EmergencyKillSwitch()
        self.memory = memory or TenantScopedMemory()
        self._handoff_key: Ed25519PrivateKey | bytes = handoff_signing_key or secrets.token_bytes(32)

    def _handoff_verify_key(self) -> Any:
        if isinstance(self._handoff_key, Ed25519PrivateKey):
            return self._handoff_key.public_key()
        return self._handoff_key

    def invoke_tool(
        self,
        *,
        tenant: str,
        agent_role: str,
        tool_name: str,
        handler: Callable[[], Any],
        budget: ExecutionBudget,
        audit: AgentAuditTrail,
        allowed_roles: frozenset[str] | None = None,
    ) -> Any:
        self.kill_switch.assert_active(tenant)
        budget.consume_step()
        contract = ALL_ANALYTICAL_AGENT_CONTRACTS.get(agent_role)
        if contract is None:
            audit.record(tenant=tenant, agent_role=agent_role, action=tool_name, status="denied_unknown_agent", detail={})
            raise AgentTrustViolation(f"ASI03: unknown agent role {agent_role!r}")
        if allowed_roles is not None and agent_role not in allowed_roles:
            audit.record(
                tenant=tenant, agent_role=agent_role, action=tool_name,
                status="denied_by_signed_policy",
                detail={"signal": "policy_role_denied", "role": agent_role},
            )
            raise AgentTrustViolation(f"ASI04/H: agent {agent_role!r} denied by signed policy")
        if tool_name not in contract.allowed_tools:
            audit.record(
                tenant=tenant, agent_role=agent_role, action=tool_name,
                status="denied_unauthorized_tool_use",
                detail={"signal": "unauthorized_tool_use", "allowed": sorted(contract.allowed_tools)},
            )
            raise AgentTrustViolation(f"ASI02/ASI10: agent {agent_role!r} not permitted to invoke tool {tool_name!r}")
        result = handler()
        self.kill_switch.assert_active(tenant)
        budget.check_active()
        audit.record(
            tenant=tenant, agent_role=agent_role, action=tool_name, status="ok",
            detail={"service_identity": contract.service_identity},
        )
        return result

    def investigate(
        self,
        *,
        tenant: str,
        events: list[AnySecurityEvent],
        until: datetime,
        graph: dict[str, Any] | None = None,
        freshness_report: dict[str, Any] | None = None,
        untrusted_notes: list[UntrustedContentEnvelope] | None = None,
        components: list[SoftwareComponent] | None = None,
        advisories: list[TrustedAdvisoryRecord] | None = None,
        raw_untrusted_advisories: list[dict[str, Any]] | None = None,
        service_accounts: list[ServiceAccountRecord] | None = None,
        cloud_configs: list[CloudConfigObservation] | None = None,
        cloud_baseline: dict[str, dict[str, Any]] | None = None,
        expected_digests: dict[tuple[str, str, str], str] | None = None,
        remediated_keys: set[tuple[str, str]] | None = None,
        api_observations: list[ApplicationApiObservation] | None = None,
        financial_transactions: list[FinancialTransactionObservation] | None = None,
        data_observations: list[DataAccessObservation] | None = None,
        repolens_bundle: RepoLensEvidenceBundle | None = None,
        asset_criticality: dict[str, int] | None = None,
        enrolled_sources: set[str] | None = None,
        revoked_sources: set[str] | None = None,
        sandbox: IsolatedContainmentSandbox | None = None,
        effect_receipt: ResponseEffectReceipt | None = None,
        policy: SignedPolicyVersion | None = None,
        policy_public_key: Ed25519PublicKey | None = None,
        budget: ExecutionBudget | None = None,
        audit_trail: AgentAuditTrail | None = None,
        include_extended_agents: bool = False,
        investigation_id: str | None = None,
        fault_inject_agent: str | None = None,
    ) -> dict[str, Any]:
        """Execute bounded concurrent read-only multi-agent defensive investigation.

        When `include_extended_agents=False` (OMEGA IV-IX default), runs all 12 hardened core agents
        genuinely (including independent Threat Intelligence).
        When `include_extended_agents=True` (or via `investigate_omega_x`), runs all 19 analytical
        defensive agents in bounded parallel DAG stages with full EvidenceGraph & Adversarial Verification.
        """
        t_start = time.perf_counter()
        self.kill_switch.assert_active(tenant)
        inv_id = investigation_id or f"inv-{uuid4().hex[:16]}"
        exec_budget = budget or ExecutionBudget(max_steps=64 if include_extended_agents else 32)
        stopped_on_arrival = exec_budget.cancelled
        audit = audit_trail if audit_trail is not None else AgentAuditTrail()
        replay_guard = HandoffReplayGuard()

        # Bound auxiliary streams too. They feed the same investigation and must
        # never be allowed to bypass the event budget or its tenant boundary.
        scoped_streams = (events, components, service_accounts, cloud_configs,
                          api_observations, financial_transactions, data_observations)
        record_count = sum(len(rows) for rows in (*scoped_streams, untrusted_notes,
                                                   advisories, raw_untrusted_advisories) if rows)
        if repolens_bundle is not None:
            record_count += len(repolens_bundle.findings)
        if record_count > exec_budget.max_events:
            raise AgentBudgetExceeded(f"ASI08: event count {record_count} exceeds budget {exec_budget.max_events}")
        if any(row.tenant != tenant for rows in scoped_streams if rows for row in rows):
            raise AgentTrustViolation("ASI03: cross-tenant telemetry rejected")
        if repolens_bundle is not None and repolens_bundle.tenant != tenant:
            raise AgentTrustViolation("ASI03: cross-tenant repository evidence rejected")

        # One causal view for every timestamped investigation input. Reuse the
        # admitted lists for both domain readers and authoritative citations.
        # Untimed inventory/policy inputs remain caller-supplied context.
        as_of = AsOfEvidence(until)
        api_observations = as_of.admit("api_observations", api_observations, lambda x: x.observed_at)
        financial_transactions = as_of.admit("financial_transactions", financial_transactions, lambda x: x.observed_at)
        data_observations = as_of.admit("data_observations", data_observations, lambda x: x.observed_at)
        cloud_configs = as_of.admit("cloud_configs", cloud_configs, lambda x: x.observed_at)
        components = as_of.admit("components", components, lambda x: x.deployed_at)
        advisories = as_of.admit("advisories", advisories, lambda x: x.published_at)
        raw_untrusted_advisories = as_of.admit(
            "raw_untrusted_advisories", raw_untrusted_advisories,
            lambda x: x.get("published_at") if isinstance(x, dict) else None,
        )
        bundles = as_of.admit("repolens_bundle", [repolens_bundle] if repolens_bundle else (), lambda x: x.generated_at)
        repolens_bundle = next(iter(bundles), None)

        allowed_roles: frozenset[str] | None = None
        policy_id: str | None = None
        policy_version: int | None = None
        max_depth = exec_budget.max_delegation_depth
        if policy is not None:
            if policy_public_key is None or not verify_policy_version(policy, policy_public_key):
                audit.record(tenant=tenant, agent_role="independent_verification", action="verify_policy", status="denied_invalid_signature", detail={})
                raise AgentTrustViolation("ASI04/ASI10: invalid signed policy version")
            allowed_roles = frozenset(policy.allowed_agent_roles)
            policy_id = policy.policy_id
            policy_version = policy.version
            max_depth = min(max_depth, policy.max_delegation_depth)
            audit.record(
                tenant=tenant, agent_role="independent_verification", action="verify_policy", status="ok",
                detail={"policy_id": policy.policy_id, "version": policy.version, "allowed_roles_count": len(allowed_roles)},
            )

        # Schedule exact agent roster & create real AgentExecutionRecords (Defect A fix!)
        active_roster = list(ALL_ANALYTICAL_AGENT_CONTRACTS.keys()) if include_extended_agents else list(CORE_12_AGENT_CONTRACTS.keys())
        exec_records: dict[str, AgentExecutionRecord] = {
            role: AgentExecutionRecord(agent_id=role, investigation_id=inv_id, tenant=tenant)
            for role in active_roster
        }
        agent_outputs: dict[str, AgentOutput] = {}
        evidence_graph = EvidenceGraph(tenant=tenant, investigation_id=inv_id)
        authenticated_handoffs: list[tuple[AuthenticatedHandoffEnvelope, dict[str, Any]]] = []
        stage_checkpoints: list[dict[str, Any]] = []

        stage_stopped = threading.Event()

        def _check_running() -> None:
            self.kill_switch.assert_active(tenant)
            exec_budget.check_active()
            if stage_stopped.is_set():
                raise AgentSuspendedError("ASI08: analytical stage stopped")

        def _is_role_allowed(role: str) -> bool:
            return allowed_roles is None or role in allowed_roles

        def _run_agent_isolated(
            role: str,
            tool_name: str,
            fn: Callable[[str], tuple[Any, AgentOutput]],
        ) -> Any | None:
            rec = exec_records[role]
            if not _is_role_allowed(role):
                rec.mark_terminal("skipped", reason="denied_by_signed_policy")
                audit.record(tenant=tenant, agent_role=role, action=tool_name, status="skipped_by_policy", detail={})
                return None
            if exec_budget.cancelled:
                rec.mark_terminal("cancelled", reason="investigation_cancelled")
                return None
            t0 = time.perf_counter()
            rec.mark_started()
            rec.tool_calls.append(tool_name)
            try:
                if fault_inject_agent == role:
                    raise RuntimeError(f"injected_agent_failure:{role}")
                aid = f"aud-{role}-{uuid4().hex}"
                def _scoped_handler():
                    _check_running()
                    value = fn(aid)
                    _check_running()
                    return value

                payload, out = self.invoke_tool(
                    tenant=tenant,
                    agent_role=role,
                    tool_name=tool_name,
                    handler=_scoped_handler,
                    budget=exec_budget,
                    audit=audit,
                    allowed_roles=allowed_roles,
                )
                # Validate at dispatch, before publication to sibling agents.
                # A typed dataclass/model alone does not bind the result to its invocation.
                if (not isinstance(out, AgentOutput) or out.tenant != tenant
                        or out.investigation_id != inv_id or out.agent_id != role
                        or out.audit_id != aid or out.effect_authorized is not False
                        or out.execution_status not in ("completed", "abstained")):
                    audit.record(tenant=tenant, agent_role=role, action=tool_name, status="denied_result_scope", detail={"audit_id": aid})
                    raise AgentTrustViolation("ASI07: agent output does not match its invocation")
                self.kill_switch.assert_active(tenant)
                if exec_budget.cancelled:
                    raise AgentSuspendedError("ASI08: investigation cancelled before result publication")
                if not exec_budget.remaining_seconds():
                    raise AgentBudgetExceeded("ASI08: investigation wall-clock deadline exceeded before publication")
                dur = (time.perf_counter() - t0) * 1000.0
                rec.audit_ids.append(aid)
                rec.mark_terminal(out.execution_status, duration_ms=dur)
                agent_outputs[role] = out
                return payload
            except (AgentTrustViolation, AgentSuspendedError, AgentBudgetExceeded):
                rec.mark_terminal("cancelled" if exec_budget.cancelled else "failed", duration_ms=(time.perf_counter() - t0) * 1000.0)
                raise
            except ValueError:
                # Re-raise explicit input/graph validation errors fail-closed
                rec.mark_terminal("failed", duration_ms=(time.perf_counter() - t0) * 1000.0, reason="invalid_input")
                raise
            except Exception as exc:
                # Safe per-agent failure isolation: never crashes sibling domain agents!
                dur = (time.perf_counter() - t0) * 1000.0
                rec.mark_terminal("failed", duration_ms=dur, reason=type(exc).__name__)
                audit.record(tenant=tenant, agent_role=role, action=tool_name, status="failed_isolated", detail={"error_type": type(exc).__name__})
                return None

        # =========================================================================
        # STAGE 1 — TELEMETRY INTEGRITY (Agent 02) + ASI01 UNTRUSTED SCAN (single audited step)
        # =========================================================================
        quarantined_notes: list[dict[str, Any]] = []

        def _run_telemetry_integrity(aid: str) -> tuple[dict[str, Any], AgentOutput]:
            scanned = [inspect_untrusted_content(env) for env in (untrusted_notes or [])]
            quarantined_notes.extend(scanned)
            return validate_telemetry_integrity(
                tenant=tenant,
                investigation_id=inv_id,
                events=events,
                until=until,
                freshness_report=freshness_report,
                quarantined_notes=scanned,
                enrolled_sources=enrolled_sources,
                revoked_sources=revoked_sources,
                audit_id=aid,
            )

        telemetry_health = _run_agent_isolated(
            "telemetry_integrity",
            "validate_telemetry_integrity",
            _run_telemetry_integrity,
        ) or {
            "freshness_status": "UNKNOWN",
            "all_fresh": False,
            "freshness_unknown": True,
            "missing_or_stale_sources": [],
            "monitoring_impairment": False,
            "quarantined_untrusted_inputs": 0,
            "corrupted_event_count": 0,
        }
        # All later stages, including authoritative citation resolution, consume
        # this view. Seeing an integrity problem must not legitimize the input.
        events, admission = _admit_observations(events, until=until, enrolled=enrolled_sources, revoked=revoked_sources)
        telemetry_health["primary_event_admission"] = admission
        telemetry_health["auxiliary_time_admission"] = as_of.counts
        missing_or_stale = list(telemetry_health.get("missing_or_stale_sources") or [])
        evidence_graph.bind_primary_evidence(_bind_primary_records(
            events=events, components=components, advisories=advisories,
            service_accounts=service_accounts, cloud_configs=cloud_configs,
            api_observations=api_observations, transactions=financial_transactions,
            data_observations=data_observations, expected_digests=expected_digests,
            repolens_bundle=repolens_bundle, tenant=tenant,
        ))
        if "telemetry_integrity" in agent_outputs:
            evidence_graph.ingest_agent_output(agent_outputs["telemetry_integrity"])
        stage_checkpoints.append({"stage": "telemetry_integrity", "completed_at": datetime.now(UTC).isoformat()})

        # =========================================================================
        # STAGE 2 — BOUNDED CONCURRENT PARALLEL DOMAIN INTELLIGENCE (Defect D fix!)
        # =========================================================================
        def _scan_advisory_text(*, source: str, text: str) -> dict[str, Any]:
            return inspect_untrusted_content(UntrustedContentEnvelope.wrap(source=source, content_type="advisory", text=text))

        parallel_tasks: dict[str, tuple[str, Callable[[str], tuple[Any, AgentOutput]]]] = {
            "threat_intelligence": (
                "assess_threat_intelligence",
                lambda aid: assess_threat_intelligence(
                    tenant=tenant,
                    investigation_id=inv_id,
                    until=until,
                    advisories=advisories,
                    raw_untrusted_advisories=raw_untrusted_advisories,
                    components=components,
                    expected_digests=expected_digests,
                    injection_scanner=_scan_advisory_text,
                    audit_id=aid,
                ),
            ),
            "network_intelligence": (
                "analyze_network_domain",
                lambda aid: analyze_network_domain(
                    tenant=tenant,
                    investigation_id=inv_id,
                    events=events,
                    until=until,
                    graph=graph,
                    missing_sources=missing_or_stale,
                    audit_id=aid,
                ),
            ),
            "identity_intelligence": (
                "analyze_identity_domain",
                lambda aid: analyze_identity_domain(
                    tenant=tenant,
                    investigation_id=inv_id,
                    events=events,
                    service_accounts=service_accounts,
                    api_observations=api_observations,
                    missing_sources=missing_or_stale,
                    audit_id=aid,
                ),
            ),
            "endpoint_intelligence": (
                "analyze_endpoint_domain",
                lambda aid: analyze_endpoint_domain(
                    tenant=tenant,
                    investigation_id=inv_id,
                    events=events,
                    missing_sources=missing_or_stale,
                    audit_id=aid,
                ),
            ),
            "exposure_management": (
                "analyze_exposure_posture",
                lambda aid: analyze_exposure_posture(
                    tenant=tenant,
                    investigation_id=inv_id,
                    components=components,
                    advisories=advisories,
                    service_accounts=service_accounts,
                    cloud_configs=cloud_configs,
                    expected_digests=expected_digests,
                    remediated_keys=remediated_keys,
                    asset_criticality=asset_criticality,
                    repolens_bundle=repolens_bundle,
                    audit_id=aid,
                ),
            ),
            "predictive_intelligence": (
                "forecast_observable_escalation",
                lambda aid: forecast_observable_escalation(
                    tenant=tenant,
                    investigation_id=inv_id,
                    events=events,
                    until=until,
                    audit_id=aid,
                ),
            ),
        }
        if include_extended_agents:
            parallel_tasks["application_api_security"] = (
                "analyze_application_api_security",
                lambda aid: analyze_application_api_security(
                    tenant=tenant,
                    investigation_id=inv_id,
                    events=events,
                    api_observations=api_observations,
                    audit_id=aid,
                ),
            )
            parallel_tasks["cloud_security"] = (
                "analyze_cloud_security",
                lambda aid: analyze_cloud_security(
                    tenant=tenant,
                    investigation_id=inv_id,
                    events=events,
                    cloud_configs=cloud_configs,
                    cloud_baseline=cloud_baseline,
                    audit_id=aid,
                ),
            )
            parallel_tasks["data_protection"] = (
                "analyze_data_protection",
                lambda aid: analyze_data_protection(
                    tenant=tenant,
                    investigation_id=inv_id,
                    events=events,
                    data_observations=data_observations,
                    audit_id=aid,
                ),
            )

        t_par = time.perf_counter()
        stage2_results: dict[str, Any] = {}
        max_workers = max(1, min(exec_budget.max_concurrency, len(parallel_tasks)))
        if stopped_on_arrival:
            # Preserve the existing fully-cancelled diagnostic receipt without
            # allocating a worker or invoking a domain handler.
            for role, (tool, fn) in parallel_tasks.items():
                stage2_results[role] = _run_agent_isolated(role, tool, fn)
        else:
            try:
                stage2_results = SHARED_ANALYTICAL_STAGE.run(
                    {
                        role: (lambda role=role, tool=tool_name, handler=fn: _run_agent_isolated(role, tool, handler))
                        for role, (tool_name, fn) in parallel_tasks.items()
                    },
                    parallelism=max_workers, check_active=_check_running,
                    remaining=exec_budget.remaining_seconds, stopped=stage_stopped,
                )
            except StageCapacityError as exc:
                raise AgentCapacityExceeded("ASI08: analytical worker capacity exhausted; retry later") from exc
        parallel_stage_ms = round((time.perf_counter() - t_par) * 1000.0, 3)

        # Agent 16 (Financial Transaction Intelligence) runs after Identity Intelligence so it receives time-scoped, non-authorizing identity risk evidence
        id_res = stage2_results.get("identity_intelligence") or {"signals": [], "compromised_principals": [], "revoked_principals": []}
        fin_res: dict[str, Any] = {"findings": [], "transactions_evaluated": 0, "legitimate_unusual_preserved": [], "can_transfer_funds": False, "can_modify_balances": False, "can_block_transactions": False, "effect_authorized": False}
        if include_extended_agents:
            fin_res = _run_agent_isolated(
                "financial_transaction_intelligence",
                "analyze_financial_transactions",
                lambda aid: analyze_financial_transactions(
                    tenant=tenant,
                    investigation_id=inv_id,
                    transactions=financial_transactions,
                    identity_risk_since=id_res.get("identity_risk_since") or {},
                    audit_id=aid,
                ),
            ) or fin_res

        # Deterministic sorted ingestion into EvidenceGraph
        for role in sorted(agent_outputs):
            if role != "telemetry_integrity":
                evidence_graph.ingest_agent_output(agent_outputs[role])

        threat_intel_res = stage2_results.get("threat_intelligence") or {"matched_threats": [], "validated_advisories_count": 0}
        net_res = stage2_results.get("network_intelligence") or {"signals": []}
        ep_res = stage2_results.get("endpoint_intelligence") or {"signals": []}
        exposure = stage2_results.get("exposure_management") or {"findings": [], "open_findings": 0, "total_findings": 0}
        forecasts = stage2_results.get("predictive_intelligence") or {}
        app_res = stage2_results.get("application_api_security") or {"findings": []}
        cloud_res = stage2_results.get("cloud_security") or {"findings": [], "configuration_drift": []}
        data_res = stage2_results.get("data_protection") or {"findings": []}

        net_signals = net_res.get("signals", [])
        id_signals = id_res.get("signals", [])
        ep_signals = ep_res.get("signals", [])
        stage_checkpoints.append({"stage": "parallel_domain_intelligence", "duration_ms": parallel_stage_ms, "workers": max_workers})

        # =========================================================================
        # STAGE 3 — ALERT TRIAGE (Agent 03), CORRELATION (Agent 09) & RCA (Agent 08)
        # =========================================================================
        domain_findings = {
            "network_intelligence": net_signals,
            "identity_intelligence": id_signals,
            "endpoint_intelligence": ep_signals,
            "application_api_security": app_res.get("findings", []),
            "cloud_security": cloud_res.get("findings", []),
            "data_protection": data_res.get("findings", []),
            "financial_transaction_intelligence": fin_res.get("findings", []),
        }
        triage = _run_agent_isolated(
            "alert_triage",
            "triage_alerts_independently",
            lambda aid: triage_alerts_independently(
                tenant=tenant,
                investigation_id=inv_id,
                events=events,
                domain_findings=domain_findings,
                asset_criticality=asset_criticality,
                audit_id=aid,
            ),
        ) or {"category_counts": {}, "class_counts": {}, "prioritized_assets": [], "preserved_conflicts": []}

        corr_out = _run_agent_isolated(
            "incident_correlation",
            "correlate_cross_domain_incidents",
            lambda aid: correlate_cross_domain_incidents(
                tenant=tenant,
                investigation_id=inv_id,
                events=events,
                until=until,
                graph=graph,
                evidence_graph=evidence_graph,
                audit_id=aid,
            ),
        ) or {"incident_count": 0, "incidents": []}

        rca_out = _run_agent_isolated(
            "rca_investigation",
            "investigate_root_cause",
            lambda aid: investigate_root_cause(
                tenant=tenant,
                investigation_id=inv_id,
                events=events,
                until=until,
                graph=graph,
                evidence_graph=evidence_graph,
                missing_sources=missing_or_stale,
                audit_id=aid,
            ),
        ) or {"state": "no_pinned_graph", "ranked": []}

        for r in ("alert_triage", "incident_correlation", "rca_investigation"):
            if r in agent_outputs:
                evidence_graph.ingest_agent_output(agent_outputs[r])

        # Authenticated handoff: alert_triage -> rca_investigation
        if "alert_triage" in agent_outputs and "rca_investigation" in agent_outputs:
            h_payload = {"prioritized_assets": triage.get("prioritized_assets", []), "incident_count": corr_out.get("incident_count", 0)}
            h_env = sign_authenticated_handoff(
                tenant=tenant,
                investigation_id=inv_id,
                sender_agent="alert_triage",
                recipient_agent="rca_investigation",
                payload=h_payload,
                evidence_refs=tuple(sorted(f"event:{e.source}:{e.event_id}" for e in events[:20])),
                visited_agents=("telemetry_integrity", "alert_triage"),
                max_depth=max_depth,
                policy_id=policy_id,
                policy_version=policy_version,
                allowed_roles=allowed_roles,
                signing_key=self._handoff_key,
            )
            authenticated_handoffs.append((h_env, h_payload))

        # Explicit abstention & uncertainty determination (fail-closed under missing/stale or UNKNOWN freshness)
        abstained = bool(telemetry_health.get("monitoring_impairment"))
        if telemetry_health.get("monitoring_impairment"):
            uncertainty_level = "high"
            uncertainty_reason = "missing_or_stale_telemetry_sources"
        elif telemetry_health.get("freshness_unknown"):
            uncertainty_level = "elevated"
            uncertainty_reason = "telemetry_freshness_unknown"
        elif rca_out.get("state") == "insufficient_evidence" and bool(rca_out.get("ranked")):
            uncertainty_level = "elevated"
            uncertainty_reason = "insufficient_rca_corroboration"
        else:
            uncertainty_level = "low"
            uncertainty_reason = "sufficient_evidence"
        abstention_state = {
            "abstained": abstained,
            "uncertainty_level": uncertainty_level,
            "reason": uncertainty_reason,
            "freshness_status": telemetry_health.get("freshness_status", "UNKNOWN"),
            "missing_or_stale_sources": sorted(missing_or_stale),
        }

        # =========================================================================
        # STAGE 4 — BUSINESS IMPACT (Agent 18) & RECOMMENDATIONS (Agent 11)
        # =========================================================================
        affected_assets = sorted(
            set(triage.get("prioritized_assets") or ())
            | {f["asset"] for f in exposure.get("findings") or ()}
            | {r["service"] for r in (rca_out.get("ranked") or ())[:3]}
        )
        business_impact: dict[str, Any] = {"assessments": [], "overall_availability_risk": 0.0, "highest_impact_asset": None, "effect_authorized": False}
        if include_extended_agents:
            business_impact = _run_agent_isolated(
                "business_impact_intelligence",
                "assess_business_impact",
                lambda aid: assess_business_impact(
                    tenant=tenant,
                    investigation_id=inv_id,
                    affected_assets=affected_assets,
                    graph=graph,
                    asset_criticality=asset_criticality,
                    audit_id=aid,
                ),
            ) or business_impact

        def _build_recommendations(aid: str) -> tuple[list[dict[str, Any]], AgentOutput]:
            t_r = time.perf_counter()
            recs: list[DefensiveRecommendation] = []
            seen_keys: set[tuple[str, str]] = set()

            def _add(action_type: Any, asset: str, provider: Any, prio: Any, rationale: str, cites: tuple[str, ...], corr_lvl: Any) -> None:
                key = (action_type, asset)
                if key in seen_keys or not cites:
                    return
                seen_keys.add(key)
                rid = f"rec-{hashlib.sha256(f'{tenant}:{action_type}:{asset}'.encode()).hexdigest()[:12]}"
                recs.append(DefensiveRecommendation(
                    recommendation_id=rid, action_type=action_type, target_asset=asset,
                    provider_class=provider, priority=prio, rationale=rationale,
                    evidence_citations=cites, corroboration_level=corr_lvl,
                ))

            if telemetry_health.get("monitoring_impairment"):
                _add(
                    "monitoring_continuity_restoration", ",".join(sorted(missing_or_stale)) or "telemetry-pipeline",
                    "service_ops", "high",
                    "Restore missing or stale telemetry sources before relying on downstream triage.",
                    tuple(f"stale_source:{s}" for s in missing_or_stale), "operational_failure",
                )
            for item in id_signals:
                if any(s in item["signals"] for s in ("authentication_anomaly", "privilege_change", "credential_compromise_pattern", "session_anomaly", "service_account_misuse")):
                    cites = tuple(item.get("citations") or ()) or tuple(f"signal:{s}" for s in item["signals"])
                    _add(
                        "identity_session_review_and_revocation", item["asset"], "idp", "critical",
                        "Review active sessions and rotate/revoke affected credentials via authorized IdP.",
                        cites, item["category"],
                    )
                if any(s in item["signals"] for s in ("unusual_config_change", "cloud_security_anomaly")):
                    cites = tuple(item.get("citations") or ()) or tuple(f"signal:{s}" for s in item["signals"])
                    _add(
                        "configuration_correction_review", item["asset"], "cloud_k8s", "high",
                        "Audit unexpected IAM/cloud/config change against approved change ticket.",
                        cites, item["category"],
                    )
            for item in ep_signals:
                cites = tuple(item.get("citations") or ()) or tuple(f"signal:{s}" for s in item["signals"])
                _add(
                    "endpoint_isolation_review", item["asset"], "edr",
                    "critical" if "ransomware_ioa" in item["signals"] else "high",
                    "Review endpoint process/FIM alert and consider operator-approved EDR containment.",
                    cites, item["category"],
                )
                if "ransomware_ioa" in item["signals"]:
                    _add(
                        "backup_protection_verification", item["asset"], "backup_dr", "critical",
                        "Verify immutable offline backups and legal-hold protection before recovery.",
                        cites, item["category"],
                    )
            for item in net_signals:
                if any(s in item["signals"] for s in ("ddos_indication", "short_swarm_ddos_pattern", "dns_amplification_signal", "abnormal_data_movement", "unexpected_service_communication", "dns_tunnel_signal")):
                    cites = tuple(item.get("citations") or ()) or tuple(f"signal:{s}" for s in item["signals"])
                    _add(
                        "network_mitigation_review", item["asset"], "waf_ddos", "high",
                        "Apply operator-approved upstream WAF/DDoS/firewall rule via qualified network provider.",
                        cites, item["category"],
                    )
            for item in app_res.get("findings") or ():
                if item["category"] == "suspicious_observation":
                    cites = tuple(item.get("citations") or ()) or tuple(f"signal:{s}" for s in item["signals"])
                    _add(
                        "network_mitigation_review", item["asset"], "waf_ddos", "high",
                        "Review abnormal API/BOLA authorization violations and apply scoped API gateway rate limits.",
                        cites, "suspicious_observation",
                    )
            for item in cloud_res.get("findings") or ():
                cites = tuple(item.get("citations") or ()) or tuple(f"signal:{s}" for s in item["signals"])
                _add(
                    "configuration_correction_review", item["asset"], "cloud_k8s", "high",
                    "Remediate cloud/Kubernetes IAM or configuration drift via approved change review.",
                    cites, item["category"],
                )
            for item in data_res.get("findings") or ():
                cites = tuple(item.get("citations") or ()) or tuple(f"signal:{s}" for s in item["signals"])
                _add(
                    "data_access_policy_review", item["asset"], "data_dlp", "critical",
                    "Review the cited data access against its authorization, destination and role scope. No transfer of sensitive data is presumed.",
                    cites, "suspicious_observation",
                )
            for item in fin_res.get("findings") or ():
                category = item.get("category")
                cites = tuple(c for c in (item.get("citations") or ()) if isinstance(c, str) and c)
                if category not in ("suspicious_observation", "operational_failure") or not cites:
                    continue
                _add(
                    "financial_transaction_review", item["asset"], "fraud_ops", "high",
                    "Escalate financial transaction/reconciliation anomaly to human fraud & settlement review (no autonomous blocking).",
                    cites, category,
                )
            if not abstained:
                for p in triage.get("prioritized_queue") or ():
                    if p["primary_category"] == "operational_failure" and any(s in p["signals"] for s in ("service_degradation", "resource_saturation")):
                        cites = tuple((p.get("citations_by_category") or {}).get("operational_failure") or ())
                        if not cites:
                            continue
                        _add(
                            "controlled_service_restoration_review", p["asset"], "service_ops", "medium",
                            "Review operational degradation evidence and execute approved service restoration runbook.",
                            cites, "operational_failure",
                        )
            for f in (exposure.get("findings") or [])[:5]:
                if f.get("remediation_status") == "open":
                    cites = tuple(f.get("citations") or ())
                    _add(
                        "patch_prioritization_review", f["asset"], "patch_mgmt", f["priority"],
                        f"Prioritize verified remediation for {f['category']} ({f.get('advisory_id') or f.get('package') or f['asset']}).",
                        cites, "suspicious_observation",
                    )

            dumped = [r.model_dump() for r in recs]
            enriched = enrich_recommendations_with_impact(
                recommendations=dumped,
                business_impact=business_impact,
                until=until,
            )
            dur = (time.perf_counter() - t_r) * 1000.0
            out = AgentOutput(
                agent_id="response_recommendation",
                investigation_id=inv_id,
                tenant=tenant,
                input_evidence_refs=tuple(sorted({c for r in enriched for c in r["evidence_citations"]})[:100]),
                observations=tuple(enriched[:15]),
                hypotheses=(),
                counterevidence=(),
                confidence=0.84 if enriched else 0.72,
                confidence_limitations=("recommendations_are_strictly_non_authorizing",),
                missing_information=(),
                recommended_next_step="Submit impact-ranked reversible recommendations to Adversarial and Independent Verification.",
                execution_status="completed",
                audit_id=aid,
                duration_ms=round(dur, 3),
            )
            return enriched, out

        recommendations = _run_agent_isolated(
            "response_recommendation",
            "rank_impact_aware_recommendations",
            _build_recommendations,
        ) or []

        # =========================================================================
        # STAGE 5 — ADVERSARIAL VERIFICATION (Agent 17) & INDEPENDENT VERIFICATION (Agent 12)
        # =========================================================================
        adversarial_report: dict[str, Any] = {
            "challenged_assumptions_count": 0,
            "challenges": [],
            "alternative_hypotheses": [],
            "evidence_poisoning_flags": [],
            "recommendation_safety_concerns": [],
            "auto_agreed": False,
            "effect_authorized": False,
        }
        if include_extended_agents:
            adversarial_report = _run_agent_isolated(
                "adversarial_verification",
                "challenge_hypotheses_and_assumptions",
                lambda aid: run_adversarial_verification(
                    tenant=tenant,
                    investigation_id=inv_id,
                    agent_outputs=agent_outputs,
                    evidence_graph=evidence_graph,
                    telemetry_integrity=telemetry_health,
                    recommendations=recommendations,
                    audit_id=aid,
                ),
            ) or adversarial_report

        # Authenticated handoff: response_recommendation -> independent_verification
        if "response_recommendation" in agent_outputs and _is_role_allowed("independent_verification"):
            vh_payload = {"triage": triage.get("category_counts", {}), "exposure_open": exposure.get("open_findings", 0), "rec_count": len(recommendations)}
            vh_env = sign_authenticated_handoff(
                tenant=tenant,
                investigation_id=inv_id,
                sender_agent="response_recommendation",
                recipient_agent="independent_verification",
                payload=vh_payload,
                evidence_refs=tuple(sorted({c for r in recommendations for c in r.get("evidence_citations", ())})[:30]),
                visited_agents=("telemetry_integrity", "alert_triage", "response_recommendation"),
                max_depth=max_depth,
                policy_id=policy_id,
                policy_version=policy_version,
                allowed_roles=allowed_roles,
                signing_key=self._handoff_key,
            )
            authenticated_handoffs.append((vh_env, vh_payload))

        # Reuse the same authoritative roster, including ambiguity removal.
        # Source-outage reporting remains a dedicated read-only review contract.
        authoritative_bindings = evidence_graph.primary_bindings()
        authoritative_refs = set(authoritative_bindings)
        authoritative_refs.update(f"stale_source:{s}" for s in missing_or_stale)
        # Keep exact approved input records separately from agents' derived
        # observations, so independent exposure review can reproduce the match.
        exposure_sources: dict[str, ExposureSource] = {}
        for row in (*(components or ()), *(advisories or ()), *(cloud_configs or ()), *(service_accounts or ())):
            exposure_sources[exposure_source_ref(row)] = row
        digest_manifest = PreparedDigestManifest(expected_digests)
        for component in components or ():
            pin = artifact_digest_pin(component, digest_manifest)
            if pin is not None:
                exposure_sources[exposure_source_ref(pin)] = pin
        # An in-window bundle still needs the domain's independent integrity
        # check. A rejected or unavailable exposure scan cannot confer authority.
        if (repolens_bundle is not None and exposure.get("repolens_integration", {}).get("status") == "verified"
                and verify_repolens_bundle(repolens_bundle, expected_tenant=tenant)[0]):
            for rf in repolens_bundle.findings:
                source = repolens_exposure_source(repolens_bundle, rf)
                exposure_sources[exposure_source_ref(source)] = source
        # Every exact exposure source must also exist in the sealed roster.
        exposure_sources = {ref: row for ref, row in exposure_sources.items() if ref in authoritative_refs}

        # One bounded same-input review, after adversarial critique and before
        # independent verification. No new data/tool request, recursion or
        # analytical enrollment. The shared investigation stop gate applies.
        collective_review = evidence_graph.review_assets(
            cutoff=until,
            role_statuses={role: rec.status for role, rec in exec_records.items()
                           if role not in ("independent_verification", "recovery_outcome_verification")},
            freshness_status=telemetry_health.get("freshness_status", "UNKNOWN"),
            check_active=None if stopped_on_arrival else _check_running,
        )
        audit.record(
            tenant=tenant, agent_role="control_plane", action="collective_review",
            status=collective_review["status"],
            detail={"nodes_examined": collective_review["nodes_examined"],
                    "assets_reviewed": len(collective_review["assets"]),
                    "effect_authorized": False},
        )

        verification = _run_agent_isolated(
            "independent_verification",
            "adjudicate_investigation_evidence",
            lambda aid: run_independent_verification(
                tenant=tenant,
                investigation_id=inv_id,
                authoritative_evidence_refs=authoritative_refs,
                authoritative_exposure_sources=exposure_sources,
                authoritative_data_sources={ref: row for row in data_observations
                                            if (ref := data_access_ref(row)) in authoritative_bindings},
                authoritative_bindings=authoritative_bindings,
                authoritative_remediated_keys=remediated_keys,
                agent_outputs=agent_outputs,
                recommendations=recommendations,
                handoffs=authenticated_handoffs,
                handoff_verify_key=self._handoff_verify_key(),
                replay_guard=replay_guard,
                adversarial_report=adversarial_report,
                audit_chain_valid=audit.verify_chain(),
                policy_id=policy_id,
                policy_version=policy_version,
                allowed_roles=allowed_roles,
                confirmed_incident_count=triage.get("category_counts", {}).get("confirmed_security_incident", 0),
                quarantined_injection_attempts=int(telemetry_health.get("quarantined_untrusted_inputs", 0)),
                telemetry_freshness_status=telemetry_health.get("freshness_status", "UNKNOWN"),
                collective_review=collective_review,
                audit_id=aid,
            ),
        ) or {"verdict": "REJECTED", "investigation_rejected": True, "audit_chain_valid": audit.verify_chain(), "effect_authorized": False}

        # =========================================================================
        # STAGE 6 — RECOVERY & OUTCOME VERIFICATION (Agent 20)
        # =========================================================================
        recovery_verification: dict[str, Any] | None = None
        if include_extended_agents:
            recovery_verification = _run_agent_isolated(
                "recovery_outcome_verification",
                "verify_recovery_and_outcomes",
                lambda aid: verify_recovery_and_outcomes(
                    tenant=tenant,
                    investigation_id=inv_id,
                    sandbox=sandbox,
                    receipt=effect_receipt,
                    audit_id=aid,
                ),
            )

        execution_accounting = summarize_execution_records(exec_records)
        total_ms = round((time.perf_counter() - t_start) * 1000.0, 3)

        result: dict[str, Any] = {
            "investigation_id": inv_id,
            "tenant": tenant,
            "until": until.isoformat(),
            # Defect A FIX: real execution count derived strictly from AgentExecutionRecord!
            "agents_invoked": execution_accounting["actually_executed_count"],
            "execution_accounting": execution_accounting,
            "investigation_profile": {
                "name": "extended_19" if include_extended_agents else "core_12",
                "selected_roles": sorted(active_roster),
                "omitted_roles": {role: "not_selected_by_profile" for role in sorted(
                    set(ALL_ANALYTICAL_AGENT_CONTRACTS) - set(active_roster))},
                "isolated_executor_is_not_an_analytical_role": True,
                "handoff_scope": "authenticated_audit_summary_not_proof_of_recipient_use",
            },
            "collective_review": collective_review,
            "concurrency_telemetry": {
                "max_workers": max_workers,
                "parallel_stage_ms": parallel_stage_ms,
                "total_investigation_ms": total_ms,
                "stage_checkpoints": stage_checkpoints,
            },
            "threat_intelligence": threat_intel_res,
            "telemetry_integrity": telemetry_health,
            "abstention": abstention_state,
            "quarantined_notes": quarantined_notes,
            "triage": triage,
            "network_intelligence": net_signals,
            "identity_intelligence": id_signals,
            "endpoint_intelligence": ep_signals,
            "exposure_management": exposure,
            "rca": rca_out,
            "incident_correlation": corr_out,
            "predictive_intelligence": forecasts,
            "recommendations": recommendations,
            "independent_verification": verification,
            "evidence_graph": evidence_graph.to_dict(),
            "authenticated_handoffs": [env.model_dump() for env, _ in authenticated_handoffs],
            "agent_outputs": {k: v.model_dump() for k, v in sorted(agent_outputs.items())},
            "audit_head_hash": audit.head_hash,
            "audit_steps": len(audit.entries),
            "effect_authorized": False,
            "promotion_eligible": False,
        }
        if include_extended_agents:
            result.update({
                "application_api_security": app_res,
                "cloud_security": cloud_res,
                "data_protection": data_res,
                "financial_transaction_intelligence": fin_res,
                "adversarial_verification": adversarial_report,
                "business_impact_intelligence": business_impact,
                "recovery_outcome_verification": recovery_verification,
                "executor_component": {
                    "component_id": CONTROLLED_EXECUTOR_CONTRACT.component_id,
                    "is_analytical_agent": False,
                    "real_world_effect_authorized": False,
                },
            })
        if not stopped_on_arrival:
            _check_running()
        return result

    def investigate_omega_x(self, **kwargs: Any) -> dict[str, Any]:
        """Execute full 19-analytical-agent TITAN OMEGA X collaborative investigation."""
        kwargs["include_extended_agents"] = True
        return self.investigate(**kwargs)

    def investigate_stream_windows(
        self,
        *,
        tenant: str,
        events: list[AnySecurityEvent],
        until: datetime,
        window_size: int = 500,
        max_total_queued: int = 5000,
        include_extended_agents: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Defect I fix: bounded windowed streaming investigation with explicit backpressure."""
        if type(max_total_queued) is not int or not 1 <= max_total_queued <= 5000:
            raise ValueError("stream queue cap must be in 1..5000")
        if type(window_size) is not int or not 1 <= window_size <= 500:
            raise ValueError("window_size must be in 1..500 to preserve bounded per-window execution")
        if len(events) > max_total_queued:
            raise BackpressureError(f"stream event volume {len(events)} exceeds backpressure cap {max_total_queued}")
        if not events:
            raise ValueError("stream requires at least one event")

        # Admit once across the entire bounded submission. Otherwise equal
        # source/event identities may land in different windows and escape the
        # local duplicate/conflict guard. Retain exclusion counts for review.
        self.kill_switch.assert_active(tenant)
        if any(event.tenant != tenant for event in events):
            raise AgentTrustViolation("ASI03: cross-tenant stream telemetry rejected")
        ordered, stream_admission = _admit_observations(
            events, until=until, enrolled=kwargs.get("enrolled_sources"),
            revoked=kwargs.get("revoked_sources"),
        )
        window_summaries: list[dict[str, Any]] = []
        all_assets: set[str] = set()
        total_recs = 0
        for w_idx in range(0, len(ordered), window_size):
            chunk = ordered[w_idx : w_idx + window_size]
            res = self.investigate(
                tenant=tenant,
                events=chunk,
                until=until,
                include_extended_agents=include_extended_agents,
                **kwargs,
            )
            all_assets.update(res["triage"].get("prioritized_assets") or ())
            total_recs += len(res["recommendations"])
            window_summaries.append({
                "window_index": w_idx // window_size,
                "events_in_window": len(chunk),
                "agents_invoked": res["agents_invoked"],
                "verdict": res["independent_verification"].get("verdict"),
                "audit_head_hash": res["audit_head_hash"],
                "recommendation_count": len(res["recommendations"]),
            })
        return {
            "tenant": tenant,
            "mode": "bounded_windowed_stream",
            "stream_admission": stream_admission,
            "stream_state": "admitted_windows_processed" if ordered else "no_admitted_observations",
            "window_profile": "extended_19" if include_extended_agents else "core_12",
            "window_scope": "independent ordered partitions at the requested cutoff; no cross-window fusion",
            "total_events_received": len(events),
            "total_events_processed": len(ordered),
            "window_size": window_size,
            "windows_processed": len(window_summaries),
            "prioritized_assets": sorted(all_assets),
            "total_recommendations": total_recs,
            "windows": window_summaries,
            "effect_authorized": False,
            "promotion_eligible": False,
        }


__all__ = [
    "AGENT_CONTRACTS",
    "ALL_ANALYTICAL_AGENT_CONTRACTS",
    "CONTROLLED_EXECUTOR_CONTRACT",
    "CORE_12_AGENT_CONTRACTS",
    "EXTENDED_ANALYTICAL_AGENT_CONTRACTS",
    "MAX_DELEGATION_DEPTH",
    "AgentAuditTrail",
    "AgentBudgetExceeded",
    "AgentContract",
    "AgentExecutionRecord",
    "AgentOutput",
    "AgentSuspendedError",
    "AgentTrustViolation",
    "AgenticDefenseControlPlane",
    "AuthenticatedHandoffEnvelope",
    "DefensiveRecommendation",
    "EmergencyKillSwitch",
    "ExecutionBudget",
    "HandoffReplayGuard",
    "MemoryRecord",
    "SignedHandoffEnvelope",
    "SignedPolicyVersion",
    "TenantScopedMemory",
    "UntrustedContentEnvelope",
    "create_handoff",
    "inspect_untrusted_content",
    "sign_authenticated_handoff",
    "sign_plugin_manifest",
    "sign_policy_version",
    "verify_plugin_manifest",
    "verify_policy_version",
]
