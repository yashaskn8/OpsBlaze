"""TITAN OMEGA X typed contracts, execution accounting, and cryptographically signed handoffs.

Foundation module with zero imports from HTTP, workflow, database, or effect-execution layers.
Implements:
- Explicit least-privilege contracts for all 19 read-only analytical agents (Agents 01-18, 20)
  plus the isolated non-analytical deterministic descriptor for Component 19.
- Real per-agent execution lifecycle records (Defect A remediation).
- Mandatory typed AgentOutput contract covering every Section 8 field.
- Cryptographically authenticated, expiring, replay-protected inter-agent handoffs (Defect E).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_DELEGATION_DEPTH = 6
HANDOFF_DOMAIN = b"opsblaze-agentic-handoff-v2\x00"

ExecutionStatus = Literal[
    "scheduled",
    "started",
    "completed",
    "failed",
    "skipped",
    "abstained",
    "cancelled",
    "timed_out",
]


@dataclass(frozen=True)
class AgentContract:
    """Explicit bounded responsibility & least-privilege contract for each logical analytical agent."""

    role_id: str
    name: str
    service_identity: str
    allowed_tools: frozenset[str]
    max_steps: int = 8
    max_events: int = 2000
    can_mutate: Literal[False] = False
    requires_independent_approval: Literal[True] = True
    agent_number: int = 0
    domain: str = "core"


@dataclass(frozen=True)
class ExecutorComponentContract:
    """Isolated deterministic descriptor for Component 19 (NOT an analytical reasoning agent)."""

    component_id: Literal["controlled_response_executor"] = "controlled_response_executor"
    name: str = "Controlled Defensive Response Executor"
    component_number: Literal[19] = 19
    is_analytical_agent: Literal[False] = False
    allowed_environments: frozenset[str] = frozenset({"simulator", "authorized_isolated_sandbox"})
    real_world_effect_authorized: Literal[False] = False
    requires_independent_signed_authorization: Literal[True] = True
    requires_precondition_validation: Literal[True] = True
    requires_postcondition_verification: Literal[True] = True
    supports_rollback: Literal[True] = True


CONTROLLED_EXECUTOR_CONTRACT = ExecutorComponentContract()


# Hardened core 12 analytical agent contracts (preserves TITAN OMEGA IV-IX role IDs & compatibility)
CORE_12_AGENT_CONTRACTS: dict[str, AgentContract] = {
    "threat_intelligence": AgentContract(
        "threat_intelligence", "Threat Intelligence Agent",
        "spiffe://opsblaze.local/agent/threat-intel",
        frozenset({"validate_advisories", "correlate_exposures", "assess_threat_intelligence"}),
        agent_number=1, domain="threat_intel",
    ),
    "telemetry_integrity": AgentContract(
        "telemetry_integrity", "Telemetry Integrity Agent",
        "spiffe://opsblaze.local/agent/telemetry-integrity",
        frozenset({"check_source_freshness", "scan_untrusted_content", "validate_telemetry_integrity"}),
        agent_number=2, domain="integrity",
    ),
    "alert_triage": AgentContract(
        "alert_triage", "Alert Triage Agent",
        "spiffe://opsblaze.local/agent/alert-triage",
        frozenset({"triage_reports", "triage_alerts_independently"}),
        agent_number=3, domain="triage",
    ),
    "network_intelligence": AgentContract(
        "network_intelligence", "Network Intelligence Agent",
        "spiffe://opsblaze.local/agent/network-intel",
        frozenset({"analyze_network_signals", "analyze_network_domain"}),
        agent_number=4, domain="network",
    ),
    "identity_intelligence": AgentContract(
        "identity_intelligence", "Identity Intelligence Agent",
        "spiffe://opsblaze.local/agent/identity-intel",
        frozenset({"analyze_identity_signals", "analyze_identity_domain"}),
        agent_number=5, domain="identity",
    ),
    "endpoint_intelligence": AgentContract(
        "endpoint_intelligence", "Endpoint Intelligence Agent",
        "spiffe://opsblaze.local/agent/endpoint-intel",
        frozenset({"analyze_endpoint_signals", "analyze_endpoint_domain"}),
        agent_number=6, domain="endpoint",
    ),
    "exposure_management": AgentContract(
        "exposure_management", "Exposure Management Agent",
        "spiffe://opsblaze.local/agent/exposure-mgmt",
        frozenset({"correlate_exposures", "analyze_exposure_posture"}),
        agent_number=7, domain="exposure",
    ),
    "rca_investigation": AgentContract(
        "rca_investigation", "RCA Investigation Agent",
        "spiffe://opsblaze.local/agent/rca-investigator",
        frozenset({"extract_rca_hypotheses", "investigate_root_cause"}),
        agent_number=8, domain="rca",
    ),
    "incident_correlation": AgentContract(
        "incident_correlation", "Incident Correlation Agent",
        "spiffe://opsblaze.local/agent/incident-correlator",
        frozenset({"extract_correlated_incidents", "correlate_cross_domain_incidents"}),
        agent_number=9, domain="correlation",
    ),
    "predictive_intelligence": AgentContract(
        "predictive_intelligence", "Predictive Intelligence Agent",
        "spiffe://opsblaze.local/agent/predictive-intel",
        frozenset({"extract_forecasts", "forecast_observable_escalation"}),
        agent_number=10, domain="forecasting",
    ),
    "response_recommendation": AgentContract(
        "response_recommendation", "Response Recommendation Agent",
        "spiffe://opsblaze.local/agent/response-recommender",
        frozenset({"generate_bounded_recommendations", "rank_impact_aware_recommendations"}),
        agent_number=11, domain="recommendation",
    ),
    "independent_verification": AgentContract(
        "independent_verification", "Independent Verification Agent",
        "spiffe://opsblaze.local/agent/independent-verifier",
        frozenset({"verify_conclusions_and_citations", "adjudicate_investigation_evidence"}),
        agent_number=12, domain="verification",
    ),
}

# TITAN OMEGA X additional analytical defensive agents (Agents 13-18 and Agent 20; Component 19 is isolated executor)
EXTENDED_ANALYTICAL_AGENT_CONTRACTS: dict[str, AgentContract] = {
    "application_api_security": AgentContract(
        "application_api_security", "Application and API Security Agent",
        "spiffe://opsblaze.local/agent/app-api-security",
        frozenset({"analyze_application_api_security"}),
        agent_number=13, domain="application_api",
    ),
    "cloud_security": AgentContract(
        "cloud_security", "Cloud Security Agent",
        "spiffe://opsblaze.local/agent/cloud-security",
        frozenset({"analyze_cloud_security"}),
        agent_number=14, domain="cloud",
    ),
    "data_protection": AgentContract(
        "data_protection", "Data Protection Agent",
        "spiffe://opsblaze.local/agent/data-protection",
        frozenset({"analyze_data_protection"}),
        agent_number=15, domain="data_protection",
    ),
    "financial_transaction_intelligence": AgentContract(
        "financial_transaction_intelligence", "Financial Transaction Intelligence Agent",
        "spiffe://opsblaze.local/agent/financial-txn-intel",
        frozenset({"analyze_financial_transactions"}),
        agent_number=16, domain="financial",
    ),
    "adversarial_verification": AgentContract(
        "adversarial_verification", "Adversarial Verification Agent",
        "spiffe://opsblaze.local/agent/adversarial-verifier",
        frozenset({"challenge_hypotheses_and_assumptions"}),
        agent_number=17, domain="adversarial_verification",
    ),
    "business_impact_intelligence": AgentContract(
        "business_impact_intelligence", "Business Impact Intelligence Agent",
        "spiffe://opsblaze.local/agent/business-impact",
        frozenset({"assess_business_impact"}),
        agent_number=18, domain="business_impact",
    ),
    "recovery_outcome_verification": AgentContract(
        "recovery_outcome_verification", "Recovery and Outcome Verification Agent",
        "spiffe://opsblaze.local/agent/recovery-verifier",
        frozenset({"verify_recovery_and_outcomes"}),
        agent_number=20, domain="recovery_verification",
    ),
}

ALL_ANALYTICAL_AGENT_CONTRACTS: dict[str, AgentContract] = {
    **CORE_12_AGENT_CONTRACTS,
    **EXTENDED_ANALYTICAL_AGENT_CONTRACTS,
}


class AgentOutput(BaseModel):
    """Mandatory structured output produced by every TITAN OMEGA X analytical agent."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    agent_id: str = Field(min_length=2, max_length=64)
    investigation_id: str = Field(min_length=4, max_length=128)
    tenant: str = Field(min_length=1, max_length=96)
    input_evidence_refs: tuple[str, ...] = Field(default_factory=tuple)
    observations: tuple[dict[str, Any], ...] = Field(default_factory=tuple)
    hypotheses: tuple[dict[str, Any], ...] = Field(default_factory=tuple)
    counterevidence: tuple[dict[str, Any], ...] = Field(default_factory=tuple)
    confidence: float = Field(ge=0.0, le=1.0)
    confidence_limitations: tuple[str, ...] = Field(default_factory=tuple)
    missing_information: tuple[str, ...] = Field(default_factory=tuple)
    recommended_next_step: str = Field(min_length=3, max_length=256)
    execution_status: ExecutionStatus
    audit_id: str = Field(min_length=4, max_length=128)
    duration_ms: float = Field(ge=0.0, allow_inf_nan=False)
    effect_authorized: Literal[False] = False

    @field_validator("input_evidence_refs")
    @classmethod
    def distinct_references(cls, refs: tuple[str, ...]) -> tuple[str, ...]:
        """Retain first-seen order without counting the same citation twice."""
        return tuple(dict.fromkeys(refs))


@dataclass
class AgentExecutionRecord:
    """Real lifecycle execution tracker replacing hardcoded registered-agent counts (Defect A)."""

    agent_id: str
    investigation_id: str
    tenant: str
    status: ExecutionStatus = "scheduled"
    scheduled_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: float = 0.0
    tool_calls: list[str] = field(default_factory=list)
    reason: str | None = None
    audit_ids: list[str] = field(default_factory=list)

    def mark_started(self) -> None:
        if self.status != "scheduled":
            raise ValueError("only scheduled roles can start")
        self.status = "started"
        self.started_at = datetime.now(UTC).isoformat()

    def mark_terminal(self, status: ExecutionStatus, *, duration_ms: float = 0.0, reason: str | None = None) -> None:
        if self.status == "scheduled":
            if status not in ("cancelled", "skipped"):
                raise ValueError("role has not started")
        elif self.status != "started" or status not in (
            "completed", "failed", "skipped", "abstained", "cancelled", "timed_out"
        ):
            raise ValueError("invalid terminal transition")
        if type(duration_ms) not in (int, float) or not 0 <= duration_ms <= sys.float_info.max:
            raise ValueError("expected finite nonnegative role duration")
        duration = round(float(duration_ms), 3)
        self.status = status
        self.finished_at = datetime.now(UTC).isoformat()
        self.duration_ms = duration
        if reason is not None:
            self.reason = reason

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "investigation_id": self.investigation_id,
            "tenant": self.tenant,
            "status": self.status,
            "scheduled_at": self.scheduled_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "tool_calls": list(self.tool_calls),
            "reason": self.reason,
            "audit_ids": list(self.audit_ids),
        }


def summarize_execution_records(records: dict[str, AgentExecutionRecord]) -> dict[str, Any]:
    """Derive honest execution accounting exclusively from real invocation records."""
    counts: dict[str, int] = {
        "scheduled": 0,
        "started": 0,
        "completed": 0,
        "failed": 0,
        "skipped": 0,
        "abstained": 0,
        "cancelled": 0,
        "timed_out": 0,
    }
    executed_agents: list[str] = []
    for role_id, rec in sorted(records.items()):
        counts[rec.status] = counts.get(rec.status, 0) + 1
        if rec.status in ("completed", "abstained", "failed", "timed_out"):
            executed_agents.append(role_id)
    return {
        "total_scheduled": len(records),
        "actually_executed_count": len(executed_agents),
        "actually_executed_agents": executed_agents,
        "status_counts": counts,
        "per_agent": {k: v.to_dict() for k, v in sorted(records.items())},
    }


class AuthenticatedHandoffEnvelope(BaseModel):
    """Defect E fix: cryptographically authenticated, expiring, replay-protected inter-agent handoff."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    handoff_id: str = Field(min_length=8, max_length=64)
    sender_agent: str = Field(min_length=2, max_length=64)
    recipient_agent: str = Field(min_length=2, max_length=64)
    tenant: str = Field(min_length=1, max_length=96)
    investigation_id: str = Field(min_length=4, max_length=128)
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    issued_at: str
    expires_at: str
    nonce: str = Field(min_length=16, max_length=64)
    delegation_depth: int = Field(ge=1, le=MAX_DELEGATION_DEPTH)
    visited_agents: tuple[str, ...]
    policy_id: str | None = None
    policy_version: int | None = None
    auth_scheme: Literal["ed25519", "hmac_sha256"]
    signature_hex: str = Field(pattern=r"^[0-9a-f]{64,128}$")


def _handoff_signing_bytes(body: dict[str, Any]) -> bytes:
    return HANDOFF_DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


class HandoffReplayGuard:
    """Bounded replay-protection store rejecting duplicate handoff nonces within an investigation."""

    def __init__(self, *, max_entries: int = 4096) -> None:
        self._max = max(64, max_entries)
        self._seen: dict[str, float] = {}

    def check_and_record(self, *, tenant: str, investigation_id: str, nonce: str, now_ts: float) -> bool:
        key = f"{tenant}:{investigation_id}:{nonce}"
        if key in self._seen:
            return False
        if len(self._seen) >= self._max:
            # Evict oldest entries deterministically
            oldest = sorted(self._seen.items(), key=lambda kv: kv[1])[: self._max // 4]
            for k, _ in oldest:
                self._seen.pop(k, None)
        self._seen[key] = now_ts
        return True


def sign_authenticated_handoff(
    *,
    tenant: str,
    investigation_id: str,
    sender_agent: str,
    recipient_agent: str,
    payload: dict[str, Any],
    evidence_refs: tuple[str, ...],
    visited_agents: tuple[str, ...],
    max_depth: int = MAX_DELEGATION_DEPTH,
    ttl_seconds: int = 120,
    policy_id: str | None = None,
    policy_version: int | None = None,
    allowed_roles: frozenset[str] | None = None,
    signing_key: Ed25519PrivateKey | bytes,
    now: datetime | None = None,
) -> AuthenticatedHandoffEnvelope:
    """Create a cryptographically authenticated inter-agent handoff with full provenance."""
    if sender_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS or recipient_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS:
        raise PermissionError("ASI07: unknown analytical agent role in handoff")
    if allowed_roles is not None and (sender_agent not in allowed_roles or recipient_agent not in allowed_roles):
        raise PermissionError("ASI07/H: handoff denied by signed policy role allowlist")
    if recipient_agent in visited_agents:
        raise PermissionError(f"ASI07: cyclic delegation to {recipient_agent!r} rejected")
    depth = len(visited_agents)
    if depth < 1 or depth > max_depth:
        raise RuntimeError(f"ASI07/ASI08: delegation depth {depth} exceeds limit {max_depth}")
    if not 1 <= ttl_seconds <= 3600:
        raise ValueError("handoff ttl_seconds must be in 1..3600")

    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    exp = ref_now + timedelta(seconds=ttl_seconds)
    nonce = secrets.token_hex(16)
    payload_sha = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    handoff_id = f"hoff-{hashlib.sha256(f'{tenant}:{investigation_id}:{sender_agent}:{recipient_agent}:{nonce}'.encode()).hexdigest()[:16]}"

    auth_scheme: Literal["ed25519", "hmac_sha256"] = "ed25519" if isinstance(signing_key, Ed25519PrivateKey) else "hmac_sha256"
    body = {
        "handoff_id": handoff_id,
        "sender_agent": sender_agent,
        "recipient_agent": recipient_agent,
        "tenant": tenant,
        "investigation_id": investigation_id,
        "evidence_refs": list(evidence_refs),
        "payload_sha256": payload_sha,
        "issued_at": ref_now.isoformat(),
        "expires_at": exp.isoformat(),
        "nonce": nonce,
        "delegation_depth": depth,
        "visited_agents": list(visited_agents),
        "policy_id": policy_id,
        "policy_version": policy_version,
        "auth_scheme": auth_scheme,
    }
    msg = _handoff_signing_bytes(body)
    if isinstance(signing_key, Ed25519PrivateKey):
        sig_hex = signing_key.sign(msg).hex()
    else:
        if len(signing_key) < 16:
            raise ValueError("HMAC handoff key must be >= 16 bytes")
        sig_hex = hmac.new(signing_key, msg, hashlib.sha256).hexdigest()

    return AuthenticatedHandoffEnvelope(
        handoff_id=handoff_id,
        sender_agent=sender_agent,
        recipient_agent=recipient_agent,
        tenant=tenant,
        investigation_id=investigation_id,
        evidence_refs=tuple(evidence_refs),
        payload_sha256=payload_sha,
        issued_at=ref_now.isoformat(),
        expires_at=exp.isoformat(),
        nonce=nonce,
        delegation_depth=depth,
        visited_agents=tuple(visited_agents),
        policy_id=policy_id,
        policy_version=policy_version,
        auth_scheme=auth_scheme,
        signature_hex=sig_hex,
    )


def verify_authenticated_handoff(
    envelope: AuthenticatedHandoffEnvelope,
    *,
    expected_tenant: str,
    expected_investigation_id: str,
    expected_recipient: str,
    payload: dict[str, Any],
    verify_key: Ed25519PublicKey | bytes,
    replay_guard: HandoffReplayGuard | None = None,
    expected_policy_id: str | None = None,
    expected_policy_version: int | None = None,
    allowed_roles: frozenset[str] | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Fail-closed verification of cryptographic signature, integrity, expiry, policy & replay."""
    if envelope.tenant != expected_tenant:
        return False, "tenant_mismatch"
    if envelope.investigation_id != expected_investigation_id:
        return False, "investigation_mismatch"
    if envelope.recipient_agent != expected_recipient:
        return False, "recipient_mismatch"
    if envelope.sender_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS or envelope.recipient_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS:
        return False, "unknown_agent_role"
    if allowed_roles is not None and (
        envelope.sender_agent not in allowed_roles or envelope.recipient_agent not in allowed_roles
    ):
        return False, "policy_role_denied"
    if expected_policy_id is not None and (
        envelope.policy_id != expected_policy_id or envelope.policy_version != expected_policy_version
    ):
        return False, "policy_version_mismatch"
    if envelope.recipient_agent in envelope.visited_agents:
        return False, "cyclic_delegation"

    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        issued = datetime.fromisoformat(envelope.issued_at).astimezone(UTC)
        expires = datetime.fromisoformat(envelope.expires_at).astimezone(UTC)
    except ValueError:
        return False, "malformed_timestamps"
    if ref_now > expires or issued > expires or issued > ref_now + timedelta(seconds=30):
        return False, "handoff_expired_or_future"

    expected_sha = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    if not hmac.compare_digest(expected_sha, envelope.payload_sha256):
        return False, "payload_digest_mismatch"

    body = {
        "handoff_id": envelope.handoff_id,
        "sender_agent": envelope.sender_agent,
        "recipient_agent": envelope.recipient_agent,
        "tenant": envelope.tenant,
        "investigation_id": envelope.investigation_id,
        "evidence_refs": list(envelope.evidence_refs),
        "payload_sha256": envelope.payload_sha256,
        "issued_at": envelope.issued_at,
        "expires_at": envelope.expires_at,
        "nonce": envelope.nonce,
        "delegation_depth": envelope.delegation_depth,
        "visited_agents": list(envelope.visited_agents),
        "policy_id": envelope.policy_id,
        "policy_version": envelope.policy_version,
        "auth_scheme": envelope.auth_scheme,
    }
    msg = _handoff_signing_bytes(body)
    if envelope.auth_scheme == "ed25519":
        if not isinstance(verify_key, Ed25519PublicKey):
            return False, "key_type_mismatch"
        try:
            verify_key.verify(bytes.fromhex(envelope.signature_hex), msg)
        except (InvalidSignature, ValueError):
            return False, "invalid_signature"
    else:
        if not isinstance(verify_key, (bytes, bytearray)):
            return False, "key_type_mismatch"
        expected_sig = hmac.new(bytes(verify_key), msg, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, envelope.signature_hex):
            return False, "invalid_signature"

    if replay_guard is not None:
        fresh = replay_guard.check_and_record(
            tenant=envelope.tenant,
            investigation_id=envelope.investigation_id,
            nonce=envelope.nonce,
            now_ts=ref_now.timestamp(),
        )
        if not fresh:
            return False, "replayed_handoff_nonce"

    return True, "verified"
