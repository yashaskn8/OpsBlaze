"""Workstream 5: Business Impact, Impact-Aware Recommendations, Isolated Response Executor & Recovery Verification.

Implements:
- Agent 18: Business Impact Intelligence (read-only analytical agent)
- Agent 11: Response Recommendation (hardened, reversible-first, impact-aware, expiring, non-authorizing)
- Component 19: Controlled Defensive Response Executor (SEPARATELY ISOLATED, deterministic, non-reasoning,
  requires independent signed human authorization, executes strictly in simulator/isolated sandbox;
  real-world production execution HARD-DISABLED with real_world_effect_authorized=False)
- Agent 20: Recovery and Outcome Verification (independent read-only observer verifying containment,
  service recovery, rollback outcomes, residual risk, and incident closure requirements)
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field

from backend.agentic_contracts import AgentOutput
from backend.security_rca import approved_edges

AUTHZ_DOMAIN = b"opsblaze-controlled-response-authz-v1\x00"


class ResponseAuthorizationError(PermissionError):
    """Raised fail-closed when response execution lacks valid independent authorization."""


class ResponsePreconditionError(RuntimeError):
    """Raised fail-closed when execution preconditions, fencing, ownership, or suspension fail."""


class ResponseAuthorizationGrant(BaseModel):
    """Independent Ed25519-signed human/reviewer authorization for a single isolated sandbox action."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    grant_id: str = Field(min_length=8, max_length=64)
    tenant: str = Field(min_length=1, max_length=96)
    investigation_id: str = Field(min_length=4, max_length=128)
    recommendation_id: str = Field(min_length=4, max_length=64)
    action_type: str = Field(min_length=3, max_length=64)
    target_asset: str = Field(min_length=1, max_length=96)
    target_owner: str = Field(min_length=2, max_length=64)
    approved_scope: str = Field(min_length=3, max_length=128)
    environment: Literal["simulator", "authorized_isolated_sandbox"]
    plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    authorizer_id: str = Field(min_length=3, max_length=64)
    issued_at: str
    expires_at: str
    real_world_effect_authorized: Literal[False] = False
    signature_hex: str = Field(pattern=r"^[0-9a-f]{128}$")


def compute_response_plan_digest(
    *,
    tenant: str,
    investigation_id: str,
    recommendation_id: str,
    action_type: str,
    target_asset: str,
    approved_scope: str,
) -> str:
    body = {
        "tenant": tenant,
        "investigation_id": investigation_id,
        "recommendation_id": recommendation_id,
        "action_type": action_type,
        "target_asset": target_asset,
        "approved_scope": approved_scope,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def sign_response_authorization(
    *,
    tenant: str,
    investigation_id: str,
    recommendation_id: str,
    action_type: str,
    target_asset: str,
    target_owner: str,
    approved_scope: str,
    authorizer_id: str,
    private_key: Ed25519PrivateKey,
    environment: Literal["simulator", "authorized_isolated_sandbox"] = "authorized_isolated_sandbox",
    ttl_seconds: int = 300,
    now: datetime | None = None,
) -> ResponseAuthorizationGrant:
    """Issue a signed independent authorization grant (rejects analytical agent self-authorization)."""
    if authorizer_id.startswith(("agent:", "spiffe://opsblaze.local/agent/")):
        raise ResponseAuthorizationError("analytical agents cannot self-authorize defensive mutations")
    if environment not in ("simulator", "authorized_isolated_sandbox"):
        raise ResponseAuthorizationError("production real-world execution is permanently disabled without external qualification")
    ref = (now or datetime.now(UTC)).astimezone(UTC)
    exp = ref + timedelta(seconds=ttl_seconds)
    p_digest = compute_response_plan_digest(
        tenant=tenant,
        investigation_id=investigation_id,
        recommendation_id=recommendation_id,
        action_type=action_type,
        target_asset=target_asset,
        approved_scope=approved_scope,
    )
    gid = f"authz-{hashlib.sha256(f'{tenant}:{recommendation_id}:{authorizer_id}:{ref.isoformat()}'.encode()).hexdigest()[:14]}"
    body = {
        "grant_id": gid,
        "tenant": tenant,
        "investigation_id": investigation_id,
        "recommendation_id": recommendation_id,
        "action_type": action_type,
        "target_asset": target_asset,
        "target_owner": target_owner,
        "approved_scope": approved_scope,
        "environment": environment,
        "plan_digest": p_digest,
        "authorizer_id": authorizer_id,
        "issued_at": ref.isoformat(),
        "expires_at": exp.isoformat(),
        "real_world_effect_authorized": False,
    }
    sig = private_key.sign(AUTHZ_DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hex()
    return ResponseAuthorizationGrant(**body, signature_hex=sig)


def verify_response_authorization(
    grant: ResponseAuthorizationGrant,
    *,
    public_key: Ed25519PublicKey,
    revoked_grant_ids: set[str] | None = None,
    revoked_authorizers: set[str] | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Fail-closed verification of independent authorization signature, expiry, revocation, and scope."""
    if grant.authorizer_id.startswith(("agent:", "spiffe://opsblaze.local/agent/")):
        return False, "agent_self_authorization_forbidden"
    if grant.real_world_effect_authorized is not False:
        return False, "real_world_effect_forbidden"
    if revoked_grant_ids and grant.grant_id in revoked_grant_ids:
        return False, "authorization_revoked"
    if revoked_authorizers and grant.authorizer_id in revoked_authorizers:
        return False, "authorizer_revoked"
    ref = (now or datetime.now(UTC)).astimezone(UTC)
    exp = datetime.fromisoformat(grant.expires_at).astimezone(UTC)
    if ref >= exp:
        return False, "authorization_expired"
    expected_digest = compute_response_plan_digest(
        tenant=grant.tenant,
        investigation_id=grant.investigation_id,
        recommendation_id=grant.recommendation_id,
        action_type=grant.action_type,
        target_asset=grant.target_asset,
        approved_scope=grant.approved_scope,
    )
    if grant.plan_digest != expected_digest:
        return False, "plan_digest_mismatch"
    body = grant.model_dump(exclude={"signature_hex"})
    msg = AUTHZ_DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        public_key.verify(bytes.fromhex(grant.signature_hex), msg)
    except (InvalidSignature, ValueError):
        return False, "invalid_authorization_signature"
    return True, "authorized_isolated_sandbox_only"


def assess_business_impact(
    *,
    tenant: str,
    investigation_id: str,
    affected_assets: list[str],
    graph: dict[str, Any] | None = None,
    asset_criticality: dict[str, int] | None = None,
    asset_customer_weight: dict[str, int] | None = None,
    audit_id: str = "audit-business-impact",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 18: Business Impact Intelligence (criticality, blast radius, disruption, continuity)."""
    started = time.perf_counter()
    crit_map = asset_criticality or {}
    cust_map = asset_customer_weight or {}

    rev_adj: dict[str, set[str]] = defaultdict(set)
    for caller, dependency in approved_edges(tenant, graph) or ():
        rev_adj[dependency].add(caller)

    def _upstream_dependents(asset: str) -> set[str]:
        seen = {asset}
        q = deque([asset])
        deps: set[str] = set()
        while q:
            cur = q.popleft()
            for caller in rev_adj.get(cur, ()):
                if caller not in seen:
                    seen.add(caller)
                    deps.add(caller)
                    q.append(caller)
        return deps

    assessments: list[dict[str, Any]] = []
    max_risk = 0.0
    for asset in sorted(set(affected_assets)):
        tier = crit_map.get(asset, 3)
        upstream = sorted(_upstream_dependents(asset))
        blast_radius_count = 1 + len(upstream)
        base_cust = cust_map.get(asset, {1: 50000, 2: 15000, 3: 3000, 4: 250}.get(tier, 3000))
        est_customers = base_cust + 1000 * len(upstream)
        avail_risk = min(1.0, round(0.25 * (5 - tier) + 0.06 * len(upstream), 3))
        recovery_cost_usd_range = [
            int(500 * (5 - tier) * blast_radius_count),
            int(2500 * (5 - tier) * blast_radius_count),
        ]
        financial_risk_usd_range = [
            int(1500 * (5 - tier) * blast_radius_count),
            int(12000 * (5 - tier) * blast_radius_count),
        ]
        containment_blast_level: Literal["low", "medium", "high"] = (
            "high" if (tier == 1 and len(upstream) >= 2) else ("medium" if tier <= 2 else "low")
        )
        continuity = "degraded_critical_path" if tier == 1 else ("elevated_watch" if tier == 2 else "normal_tolerance")
        max_risk = max(max_risk, avail_risk)
        assessments.append({
            "asset": asset,
            "service_criticality_tier": tier,
            "upstream_dependent_services": upstream,
            "dependency_blast_radius": blast_radius_count,
            "estimated_customer_disruption_upper_bound": est_customers,
            "availability_risk_score": avail_risk,
            "operational_recovery_cost_usd_range": recovery_cost_usd_range,
            "financial_risk_usd_range": financial_risk_usd_range,
            "response_blast_radius_level": containment_blast_level,
            "prefer_reversible_scoped_containment": containment_blast_level != "low",
            "business_continuity_posture": continuity,
        })

    assessments.sort(key=lambda r: (-r["availability_risk_score"], r["asset"]))
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "assessments": assessments,
        "overall_availability_risk": round(max_risk, 3),
        "highest_impact_asset": assessments[0]["asset"] if assessments else None,
        "cost_model_note": "bounded_deterministic_estimate_not_actuarial_guarantee",
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="business_impact_intelligence",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=tuple(sorted(affected_assets)),
        observations=tuple(assessments[:15]),
        hypotheses=(),
        counterevidence=(),
        confidence=0.80 if assessments else 0.65,
        confidence_limitations=("financial_and_customer_estimates_are_bounded_heuristic_ranges",),
        missing_information=(("no_pinned_dependency_graph_for_blast_radius",) if not graph else ()),
        recommended_next_step="Supply business-impact assessments to Response Recommendation for reversible-first ranking.",
        execution_status="completed" if assessments else "abstained",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out


def enrich_recommendations_with_impact(
    *,
    recommendations: list[dict[str, Any]],
    business_impact: dict[str, Any],
    until: datetime,
    ttl_seconds: int = 900,
) -> list[dict[str, Any]]:
    """Agent 11 hardening: rank impact-aware, reversible-first recommendations with expiry & recovery plans."""
    impact_by_asset = {a["asset"]: a for a in business_impact.get("assessments") or ()}
    expires_at = (until.astimezone(UTC) + timedelta(seconds=ttl_seconds)).isoformat()
    reversible_actions = {
        "monitoring_continuity_restoration",
        "network_mitigation_review",
        "identity_session_review_and_revocation",
        "endpoint_isolation_review",
        "configuration_correction_review",
        "controlled_service_restoration_review",
        "backup_protection_verification",
        "data_access_policy_review",
        "financial_transaction_review",
        "patch_prioritization_review",
    }
    prio_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}

    enriched: list[dict[str, Any]] = []
    for rec in recommendations:
        asset = str(rec["target_asset"])
        imp = impact_by_asset.get(asset)
        act = str(rec["action_type"])
        reversible = act in reversible_actions
        blast = imp["response_blast_radius_level"] if imp else "low"
        enriched.append({
            **rec,
            "reversible": reversible,
            "scope_limitations": f"bounded_to_asset:{asset};no_tenant_wide_disruption",
            "prerequisites": [
                "independent_human_authorization_grant",
                "target_ownership_verified",
                "rollback_plan_verified",
            ],
            "alternatives_considered": [
                "enhanced_read_only_monitoring_only",
                "scoped_rate_limiting_before_isolation",
            ],
            "recovery_plan": f"Revert {act} on {asset} via isolated sandbox rollback and verify health oracle.",
            "expires_at": expires_at,
            "business_impact_risk": imp["availability_risk_score"] if imp else 0.25,
            "response_blast_radius": blast,
            "requires_independent_approval": True,
            "effect_authorized": False,
        })

    # Rank by priority desc, reversible preference first, lower blast radius tie-breaker
    blast_rank = {"low": 0, "medium": 1, "high": 2}
    enriched.sort(
        key=lambda r: (
            -prio_rank.get(str(r.get("priority")), 1),
            0 if r["reversible"] else 1,
            blast_rank.get(str(r["response_blast_radius"]), 1),
            str(r["recommendation_id"]),
        )
    )
    return enriched


@dataclass
class SandboxTargetState:
    tenant: str
    target_asset: str
    owner: str
    version: int = 1
    healthy: bool = True
    contained: bool = False
    active_controls: list[str] = field(default_factory=list)
    fence: int = 0
    continuity_slo_ok: bool = True
    last_action_id: str | None = None


@dataclass(frozen=True)
class _RollbackBaseline:
    """One bounded pre-operation snapshot per simulated target."""
    operation_key: str
    action_type: str
    controls: tuple[str, ...]
    contained: bool
    healthy: bool
    continuity_slo_ok: bool

    def matches(self, state: SandboxTargetState) -> bool:
        return (self.controls == tuple(state.active_controls) and self.contained == state.contained
                and self.healthy == state.healthy and self.continuity_slo_ok == state.continuity_slo_ok)


@dataclass(frozen=True)
class ResponseEffectReceipt:
    effect_id: str
    tenant: str
    investigation_id: str
    recommendation_id: str
    grant_id: str
    action_type: str
    target_asset: str
    environment: str
    idempotency_key: str
    expected_version: int
    observed_version: int | None
    fence: int
    state: Literal[
        "PREPARED",
        "SENT",
        "CONFIRMED",
        "UNKNOWN",
        "FAILED",
        "PARTIAL_COMPLETION",
        "ROLLED_BACK",
        "NEEDS_REVIEW",
    ]
    precondition_passed: bool
    reversible: bool
    receipt_sha256: str
    detail: str
    created_at: str
    updated_at: str


class IsolatedContainmentSandbox:
    """Authorized isolated sandbox target environment with deterministic fault-injection hooks."""

    def __init__(self) -> None:
        self._state_lock = RLock()
        self._targets: dict[tuple[str, str], SandboxTargetState] = {}
        self._prior: dict[tuple[str, str], _RollbackBaseline] = {}
        self._rolled_back: dict[tuple[str, str], str] = {}
        self._inflight: set[tuple[str, str]] = set()
        self._applied_idempotency: dict[tuple[str, str], int] = {}

    def register_target(
        self,
        *,
        tenant: str,
        target_asset: str,
        owner: str,
        healthy: bool = True,
        version: int = 1,
    ) -> SandboxTargetState:
        with self._state_lock:
            st = SandboxTargetState(tenant=tenant, target_asset=target_asset, owner=owner, healthy=healthy, version=version)
            self._targets[(tenant, target_asset)] = st
            self._prior.pop((tenant, target_asset), None)
            self._rolled_back.pop((tenant, target_asset), None)
            return st

    def observe_read_only(
        self, *, tenant: str, target_asset: str, operation_key: str | None = None,
    ) -> dict[str, Any] | None:
        with self._state_lock:
            st = self._targets.get((tenant, target_asset))
            if st is None:
                return None
            pre = self._prior.get((tenant, target_asset))
            return {
                "tenant": st.tenant,
                "target_asset": st.target_asset,
                "owner": st.owner,
                "version": st.version,
                "healthy": st.healthy,
                "contained": st.contained,
                "active_controls": list(st.active_controls),
                "fence": st.fence,
                "continuity_slo_ok": st.continuity_slo_ok,
                # Answer an exact-scope question; never reveal the stored operation key.
                **({
                    "operation_matches": st.last_action_id == operation_key,
                    "rollback_restored": bool(
                        pre and pre.operation_key == operation_key and pre.matches(st)
                        and self._rolled_back.get((tenant, target_asset)) == operation_key
                    ),
                } if operation_key is not None else {}),
            }

    def apply_action(
        self,
        *,
        tenant: str,
        target_asset: str,
        expected_owner: str,
        action_type: str,
        expected_version: int,
        fence: int,
        idempotency_key: str,
        inject_fault: Literal[
            "none", "lost_ack", "partial_completion", "uncertain_timeout", "postcondition_unhealthy"
        ] = "none",
    ) -> tuple[str, int | None, str]:
        with self._state_lock:
            key = (tenant, target_asset)
            if key in self._inflight:
                raise ResponsePreconditionError("concurrent_conflicting_request_in_flight")
            st = self._targets.get(key)
            if st is None:
                raise ResponsePreconditionError("unknown_sandbox_target")
            if st.owner != expected_owner:
                raise ResponsePreconditionError("target_ownership_mismatch")
            if (tenant, idempotency_key) in self._applied_idempotency:
                return "CONFIRMED", self._applied_idempotency[(tenant, idempotency_key)], "idempotent_replay_exact"
            if st.version != expected_version:
                raise ResponsePreconditionError(f"target_version_conflict:expected={expected_version},actual={st.version}")
            if fence <= st.fence:
                raise ResponsePreconditionError(f"stale_fence:provided={fence},current={st.fence}")

            self._inflight.add(key)
            try:
                if inject_fault == "uncertain_timeout":
                    return "UNKNOWN", None, "provider_timeout_uncertain_outcome"
                self._prior[key] = _RollbackBaseline(
                    idempotency_key, action_type, tuple(st.active_controls), st.contained, st.healthy, st.continuity_slo_ok,
                )
                self._rolled_back.pop(key, None)
                if inject_fault == "partial_completion":
                    st.last_action_id = idempotency_key
                    st.active_controls.append(f"partial:{action_type}")
                    st.version += 1
                    st.fence = fence
                    st.healthy = False
                    st.continuity_slo_ok = False
                    return "PARTIAL_COMPLETION", st.version, "partial_containment_applied_requires_rollback"

                st.contained = True
                if action_type not in st.active_controls:
                    st.active_controls.append(action_type)
                st.version += 1
                st.fence = fence
                st.last_action_id = idempotency_key
                st.healthy = inject_fault != "postcondition_unhealthy"
                st.continuity_slo_ok = st.healthy
                self._applied_idempotency[(tenant, idempotency_key)] = st.version

                if inject_fault == "lost_ack":
                    # Effect succeeded in sandbox, but acknowledgment was lost in transit -> UNKNOWN until reconciled!
                    return "UNKNOWN", None, "lost_acknowledgment_effect_may_have_applied"
                return "CONFIRMED", st.version, "sandbox_containment_applied"
            finally:
                self._inflight.discard(key)

    def rollback_action(
        self, *, tenant: str, target_asset: str, action_type: str, operation_key: str,
        fence: int, expected_version: int, inject_recovery_failure: bool = False,
    ) -> tuple[bool, int, str]:
        with self._state_lock:
            key = (tenant, target_asset)
            st = self._targets.get(key)
            prior = self._prior.get(key)
            if st is None or prior is None:
                raise ResponsePreconditionError("no_observed_operation_for_rollback")
            if (st.last_action_id != operation_key or prior.operation_key != operation_key
                    or prior.action_type != action_type or st.fence != fence or st.version != expected_version):
                raise ResponsePreconditionError("rollback_operation_superseded_or_not_applied")
            if inject_recovery_failure:
                st.healthy = False
                st.continuity_slo_ok = False
                st.version += 1
                return False, st.version, "rollback_recovery_failed_manual_intervention_required"
            # Restore the actual before-image, including independently installed
            # controls; never assume rollback means zero controls or a healthy target.
            st.active_controls = list(prior.controls)
            st.contained, st.healthy, st.continuity_slo_ok = prior.contained, prior.healthy, prior.continuity_slo_ok
            st.version += 1
            self._rolled_back[key] = operation_key
            return True, st.version, "rollback_completed_cleanly"


class ControlledDefensiveResponseExecutor:
    """Component 19: Separately isolated deterministic executor (NOT an analytical agent)."""

    def __init__(self, *, sandbox: IsolatedContainmentSandbox) -> None:
        self.sandbox = sandbox
        self.revoked_grants: set[str] = set()
        self.revoked_authorizers: set[str] = set()
        self.suspended_tenants: set[str] = set()
        self.global_suspended: bool = False
        self.receipts: dict[str, ResponseEffectReceipt] = {}
        self._consumed_grants: set[str] = set()
        self._idem_to_effect: dict[tuple[str, str], str] = {}

    def revoke_grant(self, grant_id: str) -> None:
        self.revoked_grants.add(grant_id)

    def suspend(self, *, tenant: str | None = None) -> None:
        if tenant is None:
            self.global_suspended = True
        else:
            self.suspended_tenants.add(tenant)

    def resume(self, *, tenant: str | None = None) -> None:
        if tenant is None:
            self.global_suspended = False
        else:
            self.suspended_tenants.discard(tenant)

    def _hash_receipt(self, data: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def execute_authorized_action(
        self,
        *,
        grant: ResponseAuthorizationGrant,
        authorizer_public_key: Ed25519PublicKey,
        idempotency_key: str,
        expected_version: int,
        fence: int,
        now: datetime | None = None,
        inject_fault: Literal[
            "none", "lost_ack", "partial_completion", "uncertain_timeout", "postcondition_unhealthy"
        ] = "none",
    ) -> ResponseEffectReceipt:
        """Execute a qualified isolated sandbox containment action after verifying all preconditions."""
        if self.global_suspended or grant.tenant in self.suspended_tenants:
            raise ResponsePreconditionError("emergency_suspension_active")

        ok, reason = verify_response_authorization(
            grant,
            public_key=authorizer_public_key,
            revoked_grant_ids=self.revoked_grants,
            revoked_authorizers=self.revoked_authorizers,
            now=now,
        )
        if not ok:
            raise ResponseAuthorizationError(f"authorization_denied:{reason}")
        if (not isinstance(idempotency_key, str) or not idempotency_key.strip()
                or not idempotency_key.isprintable()
                or type(expected_version) is not int or type(fence) is not int):
            raise ResponsePreconditionError("invalid_operation_identity")

        # Idempotent replay check before consuming grant
        prior_eid = self._idem_to_effect.get((grant.tenant, idempotency_key))
        if prior_eid is not None:
            prior = self.receipts[prior_eid]
            if (prior.target_asset != grant.target_asset or prior.action_type != grant.action_type
                    or prior.grant_id != grant.grant_id or prior.investigation_id != grant.investigation_id
                    or prior.recommendation_id != grant.recommendation_id
                    or prior.expected_version != expected_version or prior.fence != fence):
                raise ResponsePreconditionError("idempotency_key_reused_for_different_intent")
            return prior

        if grant.grant_id in self._consumed_grants:
            raise ResponseAuthorizationError("authorization_grant_already_consumed")

        ref_iso = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        effect_id = f"eff-{hashlib.sha256(f'{grant.tenant}:{idempotency_key}:{grant.grant_id}'.encode()).hexdigest()[:14]}"

        # Precondition: verify target exists & owner matches before transitioning to SENT
        obs = self.sandbox.observe_read_only(tenant=grant.tenant, target_asset=grant.target_asset)
        if obs is None:
            raise ResponsePreconditionError("target_asset_not_registered_in_authorized_sandbox")
        if obs["owner"] != grant.target_owner:
            raise ResponsePreconditionError("target_owner_precondition_failed")
        if obs["version"] != expected_version:
            raise ResponsePreconditionError("target_version_precondition_failed")

        self._consumed_grants.add(grant.grant_id)
        state, obs_ver, detail = self.sandbox.apply_action(
            tenant=grant.tenant,
            target_asset=grant.target_asset,
            expected_owner=grant.target_owner,
            action_type=grant.action_type,
            expected_version=expected_version,
            fence=fence,
            idempotency_key=idempotency_key,
            inject_fault=inject_fault,
        )

        rec_body = {
            "effect_id": effect_id,
            "tenant": grant.tenant,
            "investigation_id": grant.investigation_id,
            "recommendation_id": grant.recommendation_id,
            "grant_id": grant.grant_id,
            "action_type": grant.action_type,
            "target_asset": grant.target_asset,
            "environment": grant.environment,
            "idempotency_key": idempotency_key,
            "expected_version": expected_version,
            "observed_version": obs_ver,
            "fence": fence,
            "state": state,
            "detail": detail,
        }
        receipt = ResponseEffectReceipt(
            effect_id=effect_id,
            tenant=grant.tenant,
            investigation_id=grant.investigation_id,
            recommendation_id=grant.recommendation_id,
            grant_id=grant.grant_id,
            action_type=grant.action_type,
            target_asset=grant.target_asset,
            environment=grant.environment,
            idempotency_key=idempotency_key,
            expected_version=expected_version,
            observed_version=obs_ver,
            fence=fence,
            state=state,  # type: ignore[arg-type]
            precondition_passed=True,
            reversible=True,
            receipt_sha256=self._hash_receipt(rec_body),
            detail=detail,
            created_at=ref_iso,
            updated_at=ref_iso,
        )
        self.receipts[effect_id] = receipt
        self._idem_to_effect[(grant.tenant, idempotency_key)] = effect_id
        return receipt

    def execute_rollback(
        self,
        *,
        tenant: str,
        effect_id: str,
        inject_recovery_failure: bool = False,
        now: datetime | None = None,
    ) -> ResponseEffectReceipt:
        """Execute deterministic reversible rollback for a prior sandbox containment receipt."""
        receipt = self.receipts.get(effect_id)
        if receipt is None or receipt.tenant != tenant:
            raise ResponsePreconditionError("unknown_effect_receipt_for_rollback")
        if receipt.state == "ROLLED_BACK":
            # Exact duplicate is an observation of the original receipt, not a new mutation.
            return receipt
        ok, new_ver, detail = self.sandbox.rollback_action(
            tenant=tenant,
            target_asset=receipt.target_asset,
            action_type=receipt.action_type, operation_key=receipt.idempotency_key, fence=receipt.fence,
            expected_version=receipt.observed_version if receipt.observed_version is not None else receipt.expected_version + 1,
            inject_recovery_failure=inject_recovery_failure,
        )
        ref_iso = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        new_state: Literal["ROLLED_BACK", "NEEDS_REVIEW"] = "ROLLED_BACK" if ok else "NEEDS_REVIEW"
        transition = replace(
            receipt, state=new_state, observed_version=new_ver, detail=detail, updated_at=ref_iso,
            receipt_sha256=self._hash_receipt({
                "previous_receipt_sha256": receipt.receipt_sha256, "effect_id": effect_id,
                "state": new_state, "observed_version": new_ver, "detail": detail, "updated_at": ref_iso,
            }),
        )
        self.receipts[effect_id] = transition
        return transition


def verify_recovery_and_outcomes(
    *,
    tenant: str,
    investigation_id: str,
    sandbox: IsolatedContainmentSandbox | None = None,
    receipt: ResponseEffectReceipt | None = None,
    audit_id: str = "audit-recovery-verify",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 20: Independent Recovery & Outcome Verification (never trusts executor self-report)."""
    started = time.perf_counter()

    if receipt is not None and (receipt.tenant != tenant or receipt.investigation_id != investigation_id):
        raise PermissionError("ASI03: cross-tenant or cross-investigation recovery receipt rejected")

    if receipt is None or sandbox is None:
        duration_ms = (time.perf_counter() - started) * 1000.0
        payload = {
            "lifecycle_stage": "NO_ACTION_EXECUTED",
            "action_requested": False,
            "action_accepted": False,
            "action_executed": False,
            "independently_verified": False,
            "service_recovered": None,
            "business_continuity_validated": None,
            "rollback_verified": False,
            "incident_closure_eligible": False,
            "residual_risk": "unchanged_no_containment_executed",
            "outcome_provenance_sha256": hashlib.sha256(f"{tenant}:{investigation_id}:none".encode()).hexdigest(),
            "effect_authorized": False,
        }
        out = AgentOutput(
            agent_id="recovery_outcome_verification",
            investigation_id=investigation_id,
            tenant=tenant,
            input_evidence_refs=(),
            observations=(payload,),
            hypotheses=(),
            counterevidence=(),
            confidence=0.75,
            confidence_limitations=("no_authorized_sandbox_effect_executed_in_this_run",),
            missing_information=("effect_receipt_not_present",),
            recommended_next_step="Await independent authorization and isolated sandbox execution before verifying containment.",
            execution_status="completed",
            audit_id=audit_id,
            duration_ms=round(duration_ms, 3),
        )
        return payload, out

    observed = sandbox.observe_read_only(
        tenant=tenant, target_asset=receipt.target_asset, operation_key=receipt.idempotency_key,
    )
    # The presence/absence of a control is not evidence that THIS application
    # or rollback caused it. Fence and last applied operation must match.
    operation_bound = bool(
        observed and observed.get("operation_matches") is True
        and observed["fence"] == receipt.fence and receipt.precondition_passed is True
        and receipt.environment in ("simulator", "authorized_isolated_sandbox")
    )
    if observed is None:
        lifecycle = "CLOSURE_DENIED"
        independently_verified = False
        service_recovered = False
        continuity_ok = False
        rollback_verified = False
        closure_ok = False
        residual_risk = "high_target_unobservable"
    elif receipt.state == "ROLLED_BACK":
        rollback_verified = (
            operation_bound and observed["version"] == receipt.observed_version
            and observed.get("rollback_restored") is True
            and observed["healthy"] is True
            and observed["continuity_slo_ok"] is True
        )
        lifecycle = "ROLLBACK_VERIFIED" if rollback_verified else "RECOVERY_FAILED"
        independently_verified = rollback_verified
        service_recovered = bool(observed["healthy"])
        continuity_ok = bool(observed["continuity_slo_ok"])
        closure_ok = rollback_verified
        residual_risk = "moderate_reverted_requires_monitoring" if rollback_verified else "high_rollback_incomplete"
    elif receipt.state in ("UNKNOWN", "PARTIAL_COMPLETION", "NEEDS_REVIEW"):
        # Reconcile independently via read-only observer!
        actually_applied = receipt.action_type in observed["active_controls"]
        healthy = bool(observed["healthy"])
        continuity_ok = bool(observed["continuity_slo_ok"])
        if (receipt.state == "UNKNOWN" and operation_bound and actually_applied
                and observed["version"] == receipt.expected_version + 1 and healthy and continuity_ok):
            lifecycle = "INDEPENDENTLY_VERIFIED"
            independently_verified = True
            service_recovered = True
            rollback_verified = False
            closure_ok = True
            residual_risk = "low_reconciled_after_lost_ack"
        else:
            lifecycle = "OUTCOME_UNKNOWN" if receipt.state == "UNKNOWN" else "RECOVERY_FAILED"
            independently_verified = False
            service_recovered = healthy
            rollback_verified = False
            closure_ok = False
            residual_risk = "high_uncertain_or_partial_containment_rollback_recommended"
    elif receipt.state == "CONFIRMED":
        control_present = receipt.action_type in observed["active_controls"]
        version_matches = observed["version"] == receipt.observed_version
        healthy = bool(observed["healthy"])
        continuity_ok = bool(observed["continuity_slo_ok"])
        independently_verified = operation_bound and control_present and version_matches and healthy and continuity_ok
        lifecycle = "INDEPENDENTLY_VERIFIED" if independently_verified else "CLOSURE_DENIED"
        service_recovered = healthy
        rollback_verified = False
        closure_ok = independently_verified
        residual_risk = "low_containment_and_continuity_verified" if independently_verified else "high_postcondition_failed"

    else:
        # PREPARED, SENT and FAILED never constitute independent outcome verification.
        lifecycle, residual_risk = "CLOSURE_DENIED", "high_no_verified_terminal_operation"
        independently_verified = rollback_verified = closure_ok = False
        service_recovered = bool(observed["healthy"])
        continuity_ok = bool(observed["continuity_slo_ok"])

    prov_sha = hashlib.sha256(
        json.dumps(
            {
                "tenant": tenant,
                "investigation_id": investigation_id,
                "effect_id": receipt.effect_id,
                "lifecycle": lifecycle,
                "observed": observed,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "effect_id": receipt.effect_id,
        "target_asset": receipt.target_asset,
        "action_type": receipt.action_type,
        "receipt_state": receipt.state,
        "observed_operation_bound": operation_bound,
        "lifecycle_stage": lifecycle,
        "action_requested": True,
        "action_accepted": receipt.precondition_passed,
        "executor_reported_execution": receipt.state in ("CONFIRMED", "PARTIAL_COMPLETION", "ROLLED_BACK"),
        "action_executed": operation_bound and (receipt.state in ("CONFIRMED", "PARTIAL_COMPLETION", "ROLLED_BACK")
                                                or lifecycle == "INDEPENDENTLY_VERIFIED"),
        "independently_verified": independently_verified,
        "service_recovered": service_recovered,
        "business_continuity_validated": continuity_ok,
        "rollback_verified": rollback_verified,
        "incident_closure_eligible": closure_ok,
        "residual_risk": residual_risk,
        "observed_sandbox_state": observed,
        "outcome_provenance_sha256": prov_sha,
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="recovery_outcome_verification",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=(f"receipt:{receipt.effect_id}", f"sandbox:{receipt.target_asset}"),
        observations=(payload,),
        hypotheses=(),
        counterevidence=(() if independently_verified else ({"reason": residual_risk},)),
        confidence=0.94 if independently_verified else 0.85,
        confidence_limitations=("verified_inside_authorized_isolated_sandbox_only",),
        missing_information=(),
        recommended_next_step=(
            "Eligible for verified incident closure and adjudicated learning record."
            if closure_ok else "Trigger reversible rollback or human review; incident closure denied."
        ),
        execution_status="completed",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out
