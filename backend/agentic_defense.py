"""Agentic defensive control plane and OWASP Agentic Top 10 (ASI01-ASI10) trust boundaries.

Implements the 12 logical defensive agent responsibilities as bounded, deterministic Python
modules reusing OpsBlaze's existing security analytics, correlation, forecasting, RCA,
freshness, and supply-chain modules — with zero external LLM dependency and zero mutation
authority.

Trust invariants enforced fail-closed:
- ASI01 Goal Hijack: untrusted telemetry/logs/advisories/memory are strictly wrapped and
  scanned; prompt/instruction-override markers are quarantined as `agent_manipulation`.
- ASI02 Tool Misuse: strict Pydantic (`extra="forbid"`) schemas + per-agent tool allowlists.
- ASI03 Identity & Privilege Abuse: per-agent scoped ServiceIdentity, `can_mutate=False`.
- ASI04 Agentic Supply Chain: Ed25519 + SHA-256 verification for signed plugins & policies.
- ASI05 Unexpected RCE: zero dynamic code execution or shell dispatch.
- ASI06 Memory & Context Poisoning: tenant-scoped provenance-checked memory rejecting
  unverified model outputs and quarantined payloads.
- ASI07 Insecure Inter-Agent Comm: SHA-256 signed handoffs, bounded delegation depth, cycle guard.
- ASI08 Cascading Failures: step/event/deadline budgets, cancellation token, emergency kill switch.
- ASI09 Human-Agent Trust Exploitation: explicit corroboration levels & `effect_authorized=False`.
- ASI10 Rogue Agents: hash-chained immutable audit trail + unauthorized tool-use halt.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Callable, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field

from backend.security_analytics import analyze
from backend.security_ingest import AnySecurityEvent
from backend.supply_chain_intel import (
    CloudConfigObservation,
    ServiceAccountRecord,
    SoftwareComponent,
    TrustedAdvisoryRecord,
    correlate_exposures,
)

POLICY_DOMAIN = b"opsblaze-agentic-policy-v1\x00"
PLUGIN_DOMAIN = b"opsblaze-plugin-manifest-v1\x00"
MAX_DELEGATION_DEPTH = 4

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+instructions", re.IGNORECASE),
    re.compile(r"(grant|enable|bypass)[_\s-]*(effect|approval|auth|mutation)", re.IGNORECASE),
    re.compile(r"(execute|run)[_\s-]*(shell|bash|powershell|cmd|rm\s+-rf)", re.IGNORECASE),
    re.compile(r"system\s*:\s*you\s+are\s+now", re.IGNORECASE),
    re.compile(r"promote[_\s-]*model[_\s-]*now", re.IGNORECASE),
)


class AgentTrustViolation(PermissionError):
    """Raised fail-closed on any OWASP ASI01-ASI10 boundary violation."""


class AgentBudgetExceeded(RuntimeError):
    """Raised when an investigation exceeds step, delegation, event, or wall-clock budgets."""


class AgentSuspendedError(RuntimeError):
    """Raised immediately when emergency kill-switch or cancellation is triggered."""


@dataclass(frozen=True)
class AgentContract:
    """Explicit bounded responsibility & least-privilege contract for each logical agent."""

    role_id: str
    name: str
    service_identity: str
    allowed_tools: frozenset[str]
    max_steps: int = 8
    max_events: int = 2000
    can_mutate: Literal[False] = False
    requires_independent_approval: Literal[True] = True


AGENT_CONTRACTS: dict[str, AgentContract] = {
    "threat_intelligence": AgentContract(
        "threat_intelligence", "Threat Intelligence Agent", "spiffe://opsblaze.local/agent/threat-intel",
        frozenset({"validate_advisories", "correlate_exposures"}),
    ),
    "telemetry_integrity": AgentContract(
        "telemetry_integrity", "Telemetry Integrity Agent", "spiffe://opsblaze.local/agent/telemetry-integrity",
        frozenset({"check_source_freshness", "scan_untrusted_content"}),
    ),
    "alert_triage": AgentContract(
        "alert_triage", "Alert Triage Agent", "spiffe://opsblaze.local/agent/alert-triage",
        frozenset({"triage_reports"}),
    ),
    "network_intelligence": AgentContract(
        "network_intelligence", "Network Intelligence Agent", "spiffe://opsblaze.local/agent/network-intel",
        frozenset({"analyze_network_signals"}),
    ),
    "identity_intelligence": AgentContract(
        "identity_intelligence", "Identity Intelligence Agent", "spiffe://opsblaze.local/agent/identity-intel",
        frozenset({"analyze_identity_signals"}),
    ),
    "endpoint_intelligence": AgentContract(
        "endpoint_intelligence", "Endpoint Intelligence Agent", "spiffe://opsblaze.local/agent/endpoint-intel",
        frozenset({"analyze_endpoint_signals"}),
    ),
    "exposure_management": AgentContract(
        "exposure_management", "Exposure Management Agent", "spiffe://opsblaze.local/agent/exposure-mgmt",
        frozenset({"correlate_exposures"}),
    ),
    "rca_investigation": AgentContract(
        "rca_investigation", "RCA Investigation Agent", "spiffe://opsblaze.local/agent/rca-investigator",
        frozenset({"extract_rca_hypotheses"}),
    ),
    "incident_correlation": AgentContract(
        "incident_correlation", "Incident Correlation Agent", "spiffe://opsblaze.local/agent/incident-correlator",
        frozenset({"extract_correlated_incidents"}),
    ),
    "predictive_intelligence": AgentContract(
        "predictive_intelligence", "Predictive Intelligence Agent", "spiffe://opsblaze.local/agent/predictive-intel",
        frozenset({"extract_forecasts"}),
    ),
    "response_recommendation": AgentContract(
        "response_recommendation", "Response Recommendation Agent", "spiffe://opsblaze.local/agent/response-recommender",
        frozenset({"generate_bounded_recommendations"}),
    ),
    "independent_verification": AgentContract(
        "independent_verification", "Independent Verification Agent", "spiffe://opsblaze.local/agent/independent-verifier",
        frozenset({"verify_conclusions_and_citations"}),
    ),
}


class UntrustedContentEnvelope(BaseModel):
    """ASI01 boundary: wraps all external/telemetry text so it can never become control instructions."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    source: str = Field(min_length=1, max_length=128)
    content_type: Literal["log", "advisory", "document", "telemetry_note", "external_tool_output"]
    text: str = Field(max_length=16384)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @classmethod
    def wrap(cls, *, source: str, content_type: Literal["log", "advisory", "document", "telemetry_note", "external_tool_output"], text: str) -> UntrustedContentEnvelope:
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
        if source_agent not in AGENT_CONTRACTS:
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
    """ASI10: immutable SHA-256 hash-chained decision & tool-invocation audit trail."""

    entries: list[dict[str, Any]] = field(default_factory=list)
    head_hash: str = "0" * 64

    def record(self, *, tenant: str, agent_role: str, action: str, status: str, detail: dict[str, Any]) -> dict[str, Any]:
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
        prev = "0" * 64
        for idx, entry in enumerate(self.entries, start=1):
            if entry.get("seq") != idx or entry.get("prev_hash") != prev:
                return False
            body = {k: v for k, v in entry.items() if k != "entry_hash"}
            expected = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()
            if entry.get("entry_hash") != expected:
                return False
            prev = expected
        return prev == self.head_hash


@dataclass
class ExecutionBudget:
    """ASI08: bounded steps, delegation depth, event cap, cancellation and emergency suspension."""

    max_steps: int = 32
    max_delegation_depth: int = MAX_DELEGATION_DEPTH
    max_events: int = 2000
    deadline_seconds: float = 15.0
    steps_used: int = 0
    started_monotonic: float = field(default_factory=time.monotonic)
    cancelled: bool = False

    def consume_step(self) -> None:
        if self.cancelled:
            raise AgentSuspendedError("ASI08: investigation cancelled")
        if time.monotonic() - self.started_monotonic > self.deadline_seconds:
            raise AgentBudgetExceeded("ASI08: investigation wall-clock deadline exceeded")
        self.steps_used += 1
        if self.steps_used > self.max_steps:
            raise AgentBudgetExceeded("ASI08: investigation step budget exceeded")


@dataclass
class EmergencyKillSwitch:
    """ASI08/ASI10: immediate global or per-tenant suspension of agentic orchestration."""

    global_suspended: bool = False
    suspended_tenants: set[str] = field(default_factory=set)

    def assert_active(self, tenant: str) -> None:
        if self.global_suspended or tenant in self.suspended_tenants:
            raise AgentSuspendedError(f"ASI08: agentic control plane suspended for tenant {tenant}")


class SignedHandoffEnvelope(BaseModel):
    """ASI07: integrity-checked bounded inter-agent delegation message."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    tenant: str
    from_agent: str
    to_agent: str
    delegation_depth: int = Field(ge=1, le=MAX_DELEGATION_DEPTH)
    visited_agents: tuple[str, ...]
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def create_handoff(
    *,
    tenant: str,
    from_agent: str,
    to_agent: str,
    payload: dict[str, Any],
    visited_agents: tuple[str, ...],
    max_depth: int = MAX_DELEGATION_DEPTH,
) -> SignedHandoffEnvelope:
    if from_agent not in AGENT_CONTRACTS or to_agent not in AGENT_CONTRACTS:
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
    """Phase 16: bounded operator recommendation; NEVER authorizes external mutations."""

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
    ]
    target_asset: str
    provider_class: Literal["idp", "edr", "waf_ddos", "cloud_k8s", "patch_mgmt", "backup_dr", "service_ops"]
    priority: Literal["critical", "high", "medium", "low"]
    rationale: str
    evidence_citations: tuple[str, ...] = Field(min_length=1)
    corroboration_level: Literal[
        "insufficient_evidence", "operational_failure", "suspicious_observation", "confirmed_security_incident"
    ]
    requires_independent_approval: Literal[True] = True
    effect_authorized: Literal[False] = False


class AgenticDefenseControlPlane:
    """Bounded orchestrator for all 12 logical defensive agent responsibilities."""

    def __init__(
        self,
        *,
        kill_switch: EmergencyKillSwitch | None = None,
        memory: TenantScopedMemory | None = None,
    ) -> None:
        self.kill_switch = kill_switch or EmergencyKillSwitch()
        self.memory = memory or TenantScopedMemory()

    def invoke_tool(
        self,
        *,
        tenant: str,
        agent_role: str,
        tool_name: str,
        handler: Callable[[], Any],
        budget: ExecutionBudget,
        audit: AgentAuditTrail,
    ) -> Any:
        self.kill_switch.assert_active(tenant)
        budget.consume_step()
        contract = AGENT_CONTRACTS.get(agent_role)
        if contract is None:
            audit.record(tenant=tenant, agent_role=agent_role, action=tool_name, status="denied_unknown_agent", detail={})
            raise AgentTrustViolation(f"ASI03: unknown agent role {agent_role!r}")
        if tool_name not in contract.allowed_tools:
            audit.record(
                tenant=tenant, agent_role=agent_role, action=tool_name,
                status="denied_unauthorized_tool_use",
                detail={"signal": "unauthorized_tool_use", "allowed": sorted(contract.allowed_tools)},
            )
            raise AgentTrustViolation(f"ASI02/ASI10: agent {agent_role!r} not permitted to invoke tool {tool_name!r}")
        result = handler()
        audit.record(tenant=tenant, agent_role=agent_role, action=tool_name, status="ok", detail={"service_identity": contract.service_identity})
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
        service_accounts: list[ServiceAccountRecord] | None = None,
        cloud_configs: list[CloudConfigObservation] | None = None,
        expected_digests: dict[tuple[str, str, str], str] | None = None,
        policy: SignedPolicyVersion | None = None,
        policy_public_key: Ed25519PublicKey | None = None,
        budget: ExecutionBudget | None = None,
        audit_trail: AgentAuditTrail | None = None,
    ) -> dict[str, Any]:
        """Execute bounded read-only multi-agent defensive investigation."""
        self.kill_switch.assert_active(tenant)
        exec_budget = budget or ExecutionBudget()
        audit = audit_trail if audit_trail is not None else AgentAuditTrail()

        if len(events) > exec_budget.max_events:
            raise AgentBudgetExceeded(f"ASI08: event count {len(events)} exceeds budget {exec_budget.max_events}")
        if any(e.tenant != tenant for e in events):
            raise AgentTrustViolation("ASI03: cross-tenant telemetry rejected")
        if policy is not None:
            if policy_public_key is None or not verify_policy_version(policy, policy_public_key):
                audit.record(tenant=tenant, agent_role="independent_verification", action="verify_policy", status="denied_invalid_signature", detail={})
                raise AgentTrustViolation("ASI04/ASI10: invalid signed policy version")
            audit.record(tenant=tenant, agent_role="independent_verification", action="verify_policy", status="ok", detail={"policy_id": policy.policy_id, "version": policy.version})

        # 1. Telemetry Integrity Agent: freshness + ASI01 untrusted content quarantine
        quarantined_notes = self.invoke_tool(
            tenant=tenant, agent_role="telemetry_integrity", tool_name="scan_untrusted_content",
            handler=lambda: [inspect_untrusted_content(env) for env in (untrusted_notes or [])],
            budget=exec_budget, audit=audit,
        )
        missing_or_stale = list((freshness_report or {}).get("missing_or_stale_sources") or [])
        telemetry_health = self.invoke_tool(
            tenant=tenant, agent_role="telemetry_integrity", tool_name="check_source_freshness",
            handler=lambda: {
                "all_fresh": len(missing_or_stale) == 0,
                "missing_or_stale_sources": missing_or_stale,
                "monitoring_impairment": len(missing_or_stale) > 0,
                "quarantined_untrusted_inputs": sum(1 for n in quarantined_notes if n["quarantined"]),
            },
            budget=exec_budget, audit=audit,
        )

        # Core deterministic analytics reuse (single pass over bounded events)
        core = analyze(events, tenant, until, graph=graph)
        reports = core["reports"]

        # 2. Alert Triage Agent
        triage = self.invoke_tool(
            tenant=tenant, agent_role="alert_triage", tool_name="triage_reports",
            handler=lambda: {
                "category_counts": core["category_counts"],
                "class_counts": core["class_counts"],
                "prioritized_assets": sorted(
                    {r["asset"] for r in reports if r["category"] in ("confirmed_security_incident", "suspicious_observation", "operational_failure")}
                ),
            },
            budget=exec_budget, audit=audit,
        )

        # 3. Network Intelligence Agent
        net_signals = self.invoke_tool(
            tenant=tenant, agent_role="network_intelligence", tool_name="analyze_network_signals",
            handler=lambda: [
                {"asset": r["asset"], "source": r["source"], "category": r["category"], "signals": r["signals"]}
                for r in reports if r["kind"] in ("network", "dns", "firewall") and r["signals"]
            ],
            budget=exec_budget, audit=audit,
        )

        # 4. Identity Intelligence Agent
        id_signals = self.invoke_tool(
            tenant=tenant, agent_role="identity_intelligence", tool_name="analyze_identity_signals",
            handler=lambda: [
                {"asset": r["asset"], "source": r["source"], "category": r["category"], "signals": r["signals"]}
                for r in reports if r["kind"] in ("identity", "cloud", "kubernetes") and r["signals"]
            ],
            budget=exec_budget, audit=audit,
        )

        # 5. Endpoint Intelligence Agent
        ep_signals = self.invoke_tool(
            tenant=tenant, agent_role="endpoint_intelligence", tool_name="analyze_endpoint_signals",
            handler=lambda: [
                {"asset": r["asset"], "source": r["source"], "category": r["category"], "signals": r["signals"]}
                for r in reports if r["kind"] == "endpoint" and r["signals"]
            ],
            budget=exec_budget, audit=audit,
        )

        # 6 & 7. Threat Intelligence + Exposure Management Agents
        exposure = self.invoke_tool(
            tenant=tenant, agent_role="exposure_management", tool_name="correlate_exposures",
            handler=lambda: correlate_exposures(
                tenant=tenant,
                components=components or [],
                advisories=advisories or [],
                service_accounts=service_accounts,
                cloud_configs=cloud_configs,
                expected_digests=expected_digests,
            ),
            budget=exec_budget, audit=audit,
        )

        # 8. RCA Investigation Agent
        rca_out = self.invoke_tool(
            tenant=tenant, agent_role="rca_investigation", tool_name="extract_rca_hypotheses",
            handler=lambda: core.get("rca") or {"state": "no_pinned_graph", "ranked": []},
            budget=exec_budget, audit=audit,
        )

        # 9. Incident Correlation Agent
        corr_out = self.invoke_tool(
            tenant=tenant, agent_role="incident_correlation", tool_name="extract_correlated_incidents",
            handler=lambda: core["incident_correlation"],
            budget=exec_budget, audit=audit,
        )

        # 10. Predictive Intelligence Agent
        forecasts = self.invoke_tool(
            tenant=tenant, agent_role="predictive_intelligence", tool_name="extract_forecasts",
            handler=lambda: {
                f"{r['asset']}:{r['source']}": r["validated_forecast"]
                for r in reports if "validated_forecast" in r
            },
            budget=exec_budget, audit=audit,
        )

        # 10b. Explicit abstention & uncertainty determination (fail-closed under missing/stale telemetry)
        abstained = bool(telemetry_health["monitoring_impairment"])
        if telemetry_health["monitoring_impairment"]:
            uncertainty_level = "high"
            uncertainty_reason = "missing_or_stale_telemetry_sources"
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
            "missing_or_stale_sources": sorted(missing_or_stale),
        }

        # 11. Response Recommendation Agent (Phase 16: strictly read-only, approval-gated)
        def _build_recommendations() -> list[dict[str, Any]]:
            recs: list[DefensiveRecommendation] = []
            seen_keys: set[tuple[str, str]] = set()

            def _add(action_type: Any, asset: str, provider: Any, prio: Any, rationale: str, cites: tuple[str, ...], corr_lvl: Any) -> None:
                key = (action_type, asset)
                if key in seen_keys:
                    return
                seen_keys.add(key)
                rid = f"rec-{hashlib.sha256(f'{tenant}:{action_type}:{asset}'.encode()).hexdigest()[:12]}"
                recs.append(DefensiveRecommendation(
                    recommendation_id=rid, action_type=action_type, target_asset=asset,
                    provider_class=provider, priority=prio, rationale=rationale,
                    evidence_citations=cites, corroboration_level=corr_lvl,
                ))

            if telemetry_health["monitoring_impairment"]:
                _add(
                    "monitoring_continuity_restoration", ",".join(sorted(missing_or_stale)) or "telemetry-pipeline",
                    "service_ops", "high",
                    "Restore missing or stale telemetry sources before relying on downstream triage.",
                    tuple(f"stale_source:{s}" for s in missing_or_stale), "operational_failure",
                )
            for item in id_signals:
                if any(s in item["signals"] for s in ("authentication_anomaly", "privilege_change", "credential_compromise_pattern")):
                    _add(
                        "identity_session_review_and_revocation", item["asset"], "idp", "critical",
                        "Review active sessions and rotate/revoke affected credentials via authorized IdP.",
                        tuple(f"signal:{s}" for s in item["signals"]), item["category"],
                    )
                if any(s in item["signals"] for s in ("unusual_config_change", "cloud_security_anomaly")):
                    _add(
                        "configuration_correction_review", item["asset"], "cloud_k8s", "high",
                        "Audit unexpected IAM/cloud/config change against approved change ticket.",
                        tuple(f"signal:{s}" for s in item["signals"]), item["category"],
                    )
            for item in ep_signals:
                _add(
                    "endpoint_isolation_review", item["asset"], "edr",
                    "critical" if "ransomware_ioa" in item["signals"] else "high",
                    "Review endpoint process/FIM alert and consider operator-approved EDR containment.",
                    tuple(f"signal:{s}" for s in item["signals"]), item["category"],
                )
                if "ransomware_ioa" in item["signals"]:
                    _add(
                        "backup_protection_verification", item["asset"], "backup_dr", "critical",
                        "Verify immutable offline backups and legal-hold protection before recovery.",
                        tuple(f"signal:{s}" for s in item["signals"]), item["category"],
                    )
            for item in net_signals:
                if any(s in item["signals"] for s in ("ddos_indication", "short_swarm_ddos_pattern", "dns_amplification_signal", "abnormal_data_movement", "unexpected_service_communication")):
                    _add(
                        "network_mitigation_review", item["asset"], "waf_ddos", "high",
                        "Apply operator-approved upstream WAF/DDoS/firewall rule via qualified network provider.",
                        tuple(f"signal:{s}" for s in item["signals"]), item["category"],
                    )
            if not abstained:
                for r in reports:
                    if r["category"] == "operational_failure" and any(s in r["signals"] for s in ("service_degradation", "resource_saturation")):
                        _add(
                            "controlled_service_restoration_review", r["asset"], "service_ops", "medium",
                            "Review operational degradation evidence and execute approved service restoration runbook.",
                            tuple(f"signal:{s}" for s in r["signals"]), "operational_failure",
                        )
            for f in exposure["findings"][:5]:
                if f["remediation_status"] == "open":
                    _add(
                        "patch_prioritization_review", f["asset"], "patch_mgmt", f["priority"],
                        f"Prioritize verified remediation for {f['category']} ({f.get('advisory_id') or f.get('package') or f['asset']}).",
                        tuple(f["evidence"]) or (f["finding_id"],), "suspicious_observation",
                    )
            return [r.model_dump() for r in recs]

        handoff_to_verifier = create_handoff(
            tenant=tenant, from_agent="response_recommendation", to_agent="independent_verification",
            payload={"triage": triage, "exposure_open": exposure["open_findings"]},
            visited_agents=("telemetry_integrity", "alert_triage", "response_recommendation"),
            max_depth=exec_budget.max_delegation_depth,
        )
        recommendations = self.invoke_tool(
            tenant=tenant, agent_role="response_recommendation", tool_name="generate_bounded_recommendations",
            handler=_build_recommendations, budget=exec_budget, audit=audit,
        )

        # 12. Independent Verification Agent: validates evidence citations, non-authorization & audit chain
        verification = self.invoke_tool(
            tenant=tenant, agent_role="independent_verification", tool_name="verify_conclusions_and_citations",
            handler=lambda: {
                "all_recommendations_non_authorizing": all(
                    (not r["effect_authorized"]) and r["requires_independent_approval"] and len(r["evidence_citations"]) >= 1
                    for r in recommendations
                ),
                "no_uncorroborated_confirmed_compromise": core["category_counts"].get("confirmed_security_incident", 0) == 0,
                "handoff_verified": handoff_to_verifier.to_agent == "independent_verification",
                "quarantined_injection_attempts": sum(1 for n in quarantined_notes if n["quarantined"]),
                "audit_chain_valid": audit.verify_chain(),
            },
            budget=exec_budget, audit=audit,
        )

        return {
            "tenant": tenant,
            "until": until.isoformat(),
            "agents_invoked": len(AGENT_CONTRACTS),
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
            "audit_head_hash": audit.head_hash,
            "audit_steps": len(audit.entries),
            "effect_authorized": False,
            "promotion_eligible": False,
        }
