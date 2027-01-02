"""Evidence-grounded, dependency-aware recovery planning and verification state machine.

Safety invariants:
- Strictly non-executing by default (`auto_execute=False`, requires explicit human approval).
- Never bypasses OpsBlaze's authorization, tenant isolation, or simulator-only boundaries.
- Orders recovery steps leaves/dependencies FIRST so callers are not restarted into dead deps.
- Computes blast radius, idempotency keys, preconditions, expected postconditions,
  reversibility, retry bounds, and explicit rollback checkpoints.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any, Literal

RECOVERY_TEMPLATES: dict[str, dict[str, Any]] = {
    "application_failure": {
        "action_objective": "Inspect application error traces and perform controlled restart or rollback of degraded service",
        "required_authorization": "Human operator approval (distinct reviewer required before mutation)",
        "rollback_plan": "Restore previous known-good container/process release and verify error budget",
        "postcondition_checks": [
            "Independent HTTP /health and /health/ready return 200 across stability window",
            "Application ERROR log ratio drops below 1% on fresh traffic",
        ],
    },
    "dependency_unavailable": {
        "action_objective": "Restore unavailable downstream dependency process/endpoint and validate upstream circuit recovery",
        "required_authorization": "Human operator approval for affected dependency service",
        "rollback_plan": "Maintain fail-closed degradation on callers; do not bypass auth/isolation checks",
        "postcondition_checks": [
            "Downstream dependency /health returns 200 independently",
            "Upstream caller /health/ready and error rate recover over stability window",
        ],
    },
    "configuration_mismatch": {
        "action_objective": "Reconcile drifted or mismatched runtime configuration back to pinned valid revision",
        "required_authorization": "Human operator and configuration owner approval with exact diff review",
        "rollback_plan": "Retain signed pre-change configuration snapshot for immediate revert",
        "postcondition_checks": [
            "Observed runtime config/version matches pinned revision",
            "Service /health/ready == 200 with zero config-error logs over stability window",
        ],
    },
    "resource_pressure": {
        "action_objective": "Relieve CPU, memory, connection-pool, or worker-queue saturation through bounded shedding or scaling",
        "required_authorization": "Human operator approval within capacity policy bounds",
        "rollback_plan": "Revert concurrency/pool adjustments if downstream saturation increases",
        "postcondition_checks": [
            "Queue depth and pool/CPU/memory utilization drop below 75% across stability window",
            "Request latency p95 returns within baseline envelope",
        ],
    },
    "database_contention": {
        "action_objective": "Clear blocking database lock contention or rebalance connection pool without destructive data loss",
        "required_authorization": "Human operator and DBA approval with query/lock inspection",
        "rollback_plan": "Preserve transaction integrity; avoid force-restarting primary without backup verification",
        "postcondition_checks": [
            "PostgreSQL pg_stat_activity waiting lock count == 0 and ungranted pg_locks == 0",
            "Dependent service /health/ready == 200 and query latency normalizes across stability window",
        ],
    },
    "service_process_stopped": {
        "action_objective": "Review the supervisor exit record before proposing a controlled restart",
        "required_authorization": "Human operator approval before changing service state",
        "rollback_plan": "Use the existing service rollback procedure if restart fails",
        "postcondition_checks": ["Independent supervisor and service readiness agree in a fresh observation"],
    },
    "replication_failure": {
        "action_objective": "Inspect replica WAL lag, replication slot health, and primary connectivity before controlled resync",
        "required_authorization": "Human operator and database owner approval before failover or resync",
        "rollback_plan": "Preserve primary write integrity and retain WAL segments until replica catches up",
        "postcondition_checks": ["Replication lag returns within RPO threshold and replica health returns 200"],
    },
    "settlement_delay": {
        "action_objective": "Inspect settlement batch backlog, clearing window locks, and downstream payment rail latency",
        "required_authorization": "Human operator and payments operations approval before replay or reroute",
        "rollback_plan": "Maintain idempotent batch checkpoints; avoid duplicate settlement submission",
        "postcondition_checks": ["Pending settlement queue clears within SLA and zero reconciliation mismatches remain"],
    },
    "distributed_txn_inconsistency": {
        "action_objective": "Audit two-phase commit coordinator logs and idempotency ledgers to reconcile pending transactions",
        "required_authorization": "Human operator and ledger owner approval before compensating transactions",
        "rollback_plan": "Quarantine ambiguous txn IDs for manual reconciliation; never drop committed records",
        "postcondition_checks": ["Zero unresolved prepared/divergent transactions across coordinator and participants"],
    },
    "packet_loss": {
        "action_objective": "Inspect interface drop counters, transit path congestion, and peer RTT/loss probes",
        "required_authorization": "Human operator and network owner approval before traffic draining or reroute",
        "rollback_plan": "Restore original routing weights if alternate path exhibits higher loss or congestion",
        "postcondition_checks": ["Sustained packet loss ratio drops below 1% across consecutive probe intervals"],
    },
    "link_degradation": {
        "action_objective": "Validate physical/virtual link error counters, jitter, and duplex/MTU configuration",
        "required_authorization": "Human operator and network owner approval before link drain or failover",
        "rollback_plan": "Re-enable primary link only after sustained clean error-counter window",
        "postcondition_checks": ["RTT jitter, throughput, and interface error rate return within baseline"],
    },
    "routing_instability": {
        "action_objective": "Inspect BGP/IGP session flaps, prefix churn, and next-hop convergence state",
        "required_authorization": "Human operator and network owner approval before route dampening or policy revert",
        "rollback_plan": "Keep last verified route policy snapshot ready for immediate rollback",
        "postcondition_checks": ["Routing adjacencies remain stable with zero unexpected prefix withdrawals"],
    },
    "dns_failure": {
        "action_objective": "Verify authoritative/recursive resolver health, SERVFAIL rates, and zone serial alignment",
        "required_authorization": "Human operator and DNS owner approval before resolver failover or zone reload",
        "rollback_plan": "Retain signed previous zone revision and avoid clearing healthy negative caches abruptly",
        "postcondition_checks": ["Resolver lookup success exceeds 99.9% and SERVFAIL ratio drops below 0.1%"],
    },
    "payment_authorization_failure": {
        "action_objective": "Inspect payment authorization gateway logs, issuer rejection codes, and token validation latency",
        "required_authorization": "Human operator and payments owner approval before auth-path failover",
        "rollback_plan": "Restore pinned authorization routing policy; never bypass fraud or auth checks",
        "postcondition_checks": ["Authorization success rate returns within baseline with zero unexpected 401/403 spikes"],
    },
    "ledger_inconsistency": {
        "action_objective": "Quarantine divergent ledger partition and inspect write-ahead balance checksums with DBA",
        "required_authorization": "Human operator, DBA, and finance ledger owner approval before reconciliation",
        "rollback_plan": "Preserve immutable journal entries; apply only audited compensating postings",
        "postcondition_checks": ["Double-entry balance checksums match across primary and replica ledgers"],
    },
    "reconciliation_mismatch": {
        "action_objective": "Audit unmatched settlement/ledger entries and isolate upstream processing delays",
        "required_authorization": "Human operator and reconciliation owner approval before batch replay",
        "rollback_plan": "Retain pre-replay snapshot and idempotent batch identifiers",
        "postcondition_checks": ["Unmatched reconciliation break count returns to zero across fresh settlement cycle"],
    },
    "duplicate_processing": {
        "action_objective": "Inspect idempotency key store and consumer offset commits to stop replay collisions",
        "required_authorization": "Human operator and ledger owner approval before consumer rewind or dedupe purge",
        "rollback_plan": "Maintain immutable processed-key ledger; never delete committed deduplication entries",
        "postcondition_checks": ["Duplicate transaction rejection counter stabilizes at zero on fresh ingress"],
    },
    "control_data_plane_inconsistency": {
        "action_objective": "Compare RIB/FIB forwarding tables against control-plane route state before resync",
        "required_authorization": "Human operator and network owner approval before control-plane resync or drain",
        "rollback_plan": "Preserve last-known-good forwarding policy snapshot for immediate revert",
        "postcondition_checks": ["Zero RIB/FIB divergence entries across affected routing nodes"],
    },
    "network_congestion": {
        "action_objective": "Apply bounded traffic engineering, QoS policing, or egress load balancing on congested path",
        "required_authorization": "Human operator and network owner approval before traffic steering",
        "rollback_plan": "Revert steering weights if alternate transit link approaches saturation",
        "postcondition_checks": ["Buffer drops and ECN mark rate return below operational thresholds"],
    },
    "intermittent_connectivity": {
        "action_objective": "Inspect interface flap counters, keepalive timeouts, and peer link stability",
        "required_authorization": "Human operator and network owner approval before link dampening or failover",
        "rollback_plan": "Restore original path only after consecutive stable keepalive intervals",
        "postcondition_checks": ["Zero reachability flaps across sustained observation window"],
    },
    "sqlite_schema": {
        "action_objective": "Review required schema and migration history with the database owner",
        "required_authorization": "Human operator and database owner approval before any schema change",
        "rollback_plan": "Require a verified backup and a revision-specific rollback before migration",
        "postcondition_checks": ["Required schema is present and independent service readiness recovers"],
    },
    "postgres_schema": {
        "action_objective": "Review required schema and migration history with the database owner",
        "required_authorization": "Human operator and database owner approval before any schema change",
        "rollback_plan": "Require a verified backup and a revision-specific rollback before migration",
        "postcondition_checks": ["Required schema is present and independent service readiness recovers"],
    },
}

StepState = Literal[
    "PLANNED",
    "PRECONDITION_VERIFIED",
    "EXECUTING",
    "POSTCONDITION_PENDING",
    "VERIFIED",
    "ROLLING_BACK",
    "ROLLED_BACK",
    "ROLLBACK_FAILED",
    "FAILED",
    "BLOCKED",
]

_REVERSIBLE_FAULTS = frozenset({
    "configuration_mismatch",
    "resource_pressure",
    "application_failure",
    "service_process_stopped",
    "settlement_delay",
    "routing_instability",
    "dns_failure",
    "packet_loss",
    "link_degradation",
    "replication_failure",
})


@dataclass(frozen=True)
class RecoveryStepPlan:
    step_order: int
    step_id: str
    idempotency_key: str
    target_service: str
    fault_class: str
    action_objective: str
    preconditions: tuple[str, ...]
    postconditions: tuple[str, ...]
    rollback_plan: str
    reversible: bool
    required_authorization: str
    blast_radius_services: tuple[str, ...]
    blast_radius_count: int
    timeout_seconds: int
    max_retries: int
    supporting_evidence_ids: tuple[str, ...]
    auto_execute: Literal[False] = False


@dataclass(frozen=True)
class RecoveryPlan:
    plan_id: str
    tenant_id: str
    decision: str
    steps: tuple[RecoveryStepPlan, ...]
    total_blast_radius: tuple[str, ...]
    blocked_reasons: tuple[str, ...]
    plan_sha256: str
    requires_human_approval: Literal[True] = True
    auto_execute: Literal[False] = False


def _reverse_callers(edges: tuple[list[str], ...] | list[list[str]]) -> dict[str, set[str]]:
    rev: dict[str, set[str]] = {}
    for pair in edges:
        if len(pair) == 2:
            caller, dep = pair
            rev.setdefault(dep, set()).add(caller)
    return rev


def _transitive_callers(rev: dict[str, set[str]], start: str) -> set[str]:
    seen = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        for caller in rev.get(cur, ()):
            if caller not in seen:
                seen.add(caller)
                stack.append(caller)
    seen.discard(start)
    return seen


def _dependency_order(roots: list[str], edges: tuple[list[str], ...] | list[list[str]]) -> list[str]:
    """Order dependencies BEFORE callers (leaves first); deterministic tie-break by name."""
    root_set = set(roots)
    # Build dep closure among root nodes: if root A depends (transitively) on root B, B goes first.
    fwd: dict[str, set[str]] = {}
    for pair in edges:
        if len(pair) == 2:
            fwd.setdefault(pair[0], set()).add(pair[1])

    def _reach(s: str) -> set[str]:
        seen = {s}
        stack = [s]
        while stack:
            cur = stack.pop()
            for nxt in fwd.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        seen.discard(s)
        return seen

    deps_of = {r: (_reach(r) & root_set) for r in roots}
    ordered: list[str] = []
    remaining = set(roots)
    while remaining:
        ready = sorted(r for r in remaining if not (deps_of[r] & remaining))
        if not ready:
            # Cycle among root causes: pick deterministically and record order.
            ready = [sorted(remaining)[0]]
        chosen = ready[0]
        ordered.append(chosen)
        remaining.remove(chosen)
    return ordered


def _digest(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def build_recovery_plan(
    report: Any,
    *,
    tenant_id: str,
    incident_id: str,
    approval_present: bool = False,
) -> RecoveryPlan:
    """Build an immutable, dependency-ordered, non-executing recovery plan from a diagnosis."""
    if not tenant_id or not incident_id:
        raise ValueError("tenant_id and incident_id are required")
    blocked: list[str] = []
    if report.decision != "RECOMMEND_RECOVERY" or report.abstention_reasons:
        blocked.extend(report.abstention_reasons or ("NON_ACTIONABLE_DIAGNOSIS",))
    if not report.root_causes:
        blocked.append("NO_CORROBORATED_ROOT_CAUSE")
    # The detector can identify a concrete local operation mismatch even if
    # the complete incident cause and safe recovery remain unestablished.
    # Do not let an observational site claim acquire a generic restart or
    # rollback template via this separate planning entry point. A mixed
    # diagnosis is not a complete plan either.
    if any("scope" in rc or rc.get("incident_cause_certificate") is False
           for rc in report.root_causes):
        blocked.append("SCOPED_OBSERVATION_NOT_RECOVERY_CAUSE")
    summary = getattr(report, "evidence_summary", None)
    if isinstance(summary, dict) and summary.get("required_probe_observation_complete") is False:
        # A separately observed typed fault cannot establish a complete
        # actionable plan while a predeclared operation witness is absent.
        blocked.append("REQUIRED_FUNCTIONAL_OBSERVATION_MISSING")
    if isinstance(summary, dict) and summary.get("disputed_direct_mechanisms"):
        # An independently observed typed root does not resolve opposing
        # observations of another mechanism in the same investigation.
        blocked.append("UNRESOLVED_DIRECT_MEASUREMENT_CONFLICT")
    if (isinstance(summary, dict)
            and summary.get("functional_crosscheck_scope") == "observed_unprofiled_local_integer_operations"):
        # Without a declared operation roster the cross-check never establishes
        # completeness of the functional or physical incident diagnosis.
        blocked.append("UNPROFILED_FUNCTIONAL_SCOPE_NOT_COMPLETE")
    if (isinstance(summary, dict)
            and summary.get("diversified_crosscheck_scope") == "observed_unprofiled_operational_evidence"):
        # Diverse paid observations can isolate a local mechanism but cannot
        # establish a closed incident roster or a complete recovery plan.
        blocked.append("UNPROFILED_OPERATIONAL_SCOPE_NOT_COMPLETE")
    if (isinstance(summary, dict) and (
            summary.get("root_set_scope") == "observed_dependency_rejection_incomplete_cause"
            or summary.get("unresolved_observed_dependency_rejections"))):
        blocked.append("UNRESOLVED_OBSERVED_DEPENDENCY_REJECTION")

    if blocked:
        empty_digest = _digest({"tenant_id": tenant_id, "incident_id": incident_id, "blocked": sorted(set(blocked))})
        return RecoveryPlan(
            plan_id=f"rplan-{empty_digest[:12]}",
            tenant_id=tenant_id,
            decision="BLOCKED",
            steps=(),
            total_blast_radius=(),
            blocked_reasons=tuple(sorted(set(blocked))),
            plan_sha256=empty_digest,
        )

    rev = _reverse_callers(report.dependency_edges)
    by_svc: dict[str, dict[str, tuple[str, ...]]] = {}
    for rc in report.root_causes:
        svc, fault = rc.get("service"), rc.get("fault_class")
        if not isinstance(svc, str) or not svc or not isinstance(fault, str) or not fault:
            blocked.append("INVALID_ROOT_IDENTITY")
            continue
        raw_refs = rc.get("supporting_evidence_ids")
        if (not isinstance(raw_refs, (tuple, list))
                or any(not isinstance(ref, str) or not ref for ref in raw_refs)):
            blocked.append(f"INVALID_EVIDENCE_REFS:{svc}:{fault}")
            continue
        refs = tuple(sorted(set(raw_refs)))
        if not refs:
            blocked.append(f"MISSING_EVIDENCE:{svc}:{fault}")
            continue
        # A repeated projection is not an additional recovery operation.
        # Identical normalized receipt sets collapse; disagreeing sets are
        # not silently merged into stronger evidence or duplicate runbooks.
        faults = by_svc.setdefault(svc, {})
        if fault in faults and faults[fault] != refs:
            blocked.append(f"CONFLICTING_ROOT_EVIDENCE:{svc}:{fault}")
            continue
        faults[fault] = refs

    ordered_svcs = _dependency_order(sorted(by_svc), report.dependency_edges)
    steps: list[RecoveryStepPlan] = []
    all_blast: set[str] = set()
    idx = 0
    for service_index, svc in enumerate(ordered_svcs):
        blast = sorted(_transitive_callers(rev, svc))
        all_blast.update(blast)
        all_blast.add(svc)
        for fault, sup in sorted(by_svc[svc].items()):
            tmpl = RECOVERY_TEMPLATES.get(fault)
            if tmpl is None:
                blocked.append(f"NO_RECOVERY_TEMPLATE:{fault}")
                continue
            idx += 1
            idem = hashlib.sha256(f"{tenant_id}:{incident_id}:{svc}:{fault}:{','.join(sup)}".encode("utf-8")).hexdigest()[:24]
            pre = (
                f"Evidence references intact and fresh: {len(sup)} verified records",
                "Distinct human reviewer approval grant active and unexpired"
                + (" (satisfied)" if approval_present else " (pending)"),
                f"Target service {svc} matches registered revision and tenant {tenant_id}",
                *(f"Upstream/downstream root {prev_s} stabilized or independent" for prev_s in ordered_svcs[:service_index]),
            )
            steps.append(RecoveryStepPlan(
                step_order=idx,
                step_id=f"rstep-{idx:02d}-{svc}",
                idempotency_key=idem,
                target_service=svc,
                fault_class=fault,
                action_objective=tmpl["action_objective"],
                preconditions=pre,
                postconditions=tuple(tmpl["postcondition_checks"]),
                rollback_plan=tmpl["rollback_plan"],
                reversible=fault in _REVERSIBLE_FAULTS,
                required_authorization=tmpl["required_authorization"],
                blast_radius_services=tuple(blast),
                blast_radius_count=len(blast),
                timeout_seconds=60 if fault in {"database_contention", "replication_failure"} else 30,
                max_retries=1 if fault in _REVERSIBLE_FAULTS else 0,
                supporting_evidence_ids=sup,
            ))

    if blocked:
        bd = _digest({"tenant_id": tenant_id, "incident_id": incident_id, "blocked": sorted(set(blocked))})
        return RecoveryPlan(
            plan_id=f"rplan-{bd[:12]}",
            tenant_id=tenant_id,
            decision="BLOCKED",
            steps=(),
            total_blast_radius=(),
            blocked_reasons=tuple(sorted(set(blocked))),
            plan_sha256=bd,
        )

    body = {
        "tenant_id": tenant_id,
        "incident_id": incident_id,
        "decision": "READY_FOR_APPROVAL",
        "steps": [asdict(s) for s in steps],
        "total_blast_radius": sorted(all_blast),
        "auto_execute": False,
    }
    digest = _digest(body)
    return RecoveryPlan(
        plan_id=f"rplan-{digest[:12]}",
        tenant_id=tenant_id,
        decision="READY_FOR_APPROVAL",
        steps=tuple(steps),
        total_blast_radius=tuple(sorted(all_blast)),
        blocked_reasons=(),
        plan_sha256=digest,
    )


def verify_recovery_plan_integrity(plan: RecoveryPlan, *, incident_id: str) -> bool:
    """Verify canonical digest and hard safety invariants on a RecoveryPlan."""
    if plan.auto_execute is not False or plan.requires_human_approval is not True:
        return False
    if plan.decision == "BLOCKED":
        expected = _digest({"tenant_id": plan.tenant_id, "incident_id": incident_id, "blocked": list(plan.blocked_reasons)})
        return expected == plan.plan_sha256 and not plan.steps
    body = {
        "tenant_id": plan.tenant_id,
        "incident_id": incident_id,
        "decision": plan.decision,
        "steps": [asdict(s) for s in plan.steps],
        "total_blast_radius": list(plan.total_blast_radius),
        "auto_execute": False,
    }
    return _digest(body) == plan.plan_sha256 and all(s.auto_execute is False for s in plan.steps)
