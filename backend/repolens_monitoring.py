"""Read-only, non-authorizing RepoLens observability integration for OpsBlaze."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from statistics import median
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from backend.evaluation.telemetry_benchmark import (
    dependency_sustained_shift_scores,
    quantile_linear,
    sustained_shift_scores,
)
from backend.investigator.adaptive_diagnosis import (
    PROBE_SPECS,
    DiagnosticTrainingCase,
    ProbeSpec,
    StrategyName,
    run_diagnostic_investigation,
)
from backend.operational_review import validate_config

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

REPOLENS_SERVICES: tuple[str, ...] = (
    "frontend",
    "backend",
    "postgres",
    "redis",
    "worker_dispatcher",
    "worker_admission_broker",
    "acquisition_worker",
    "github_egress_proxy",
    "analysis_worker",
    "scanner_worker",
    "llm_router",
    "external_llm_providers",
    "prometheus",
    "loki",
    "otel_collector",
)

REPOLENS_MONITORED_CORE: tuple[str, ...] = (
    "frontend",
    "backend",
    "postgres",
    "redis",
    "worker_dispatcher",
    "acquisition_worker",
    "llm_router",
    "scanner_worker",
)

REPOLENS_SOURCE_EDGES: tuple[tuple[str, str, str, str], ...] = (
    ("frontend", "backend", "direct", "deploy/k3s/workloads/app.yaml:1-220"),
    ("backend", "postgres", "direct", "deploy/k3s/private/database.yaml:1-90"),
    ("backend", "redis", "optional", "backend/app/core/redis.py:1-206"),
    ("backend", "worker_dispatcher", "direct", "backend/app/execution/dispatcher.py:1-100"),
    ("backend", "llm_router", "direct", "backend/app/llm/router.py:57-92"),
    ("llm_router", "external_llm_providers", "external_boundary", "backend/app/llm/router.py:73-88"),
    ("worker_dispatcher", "postgres", "direct", "backend/app/execution/dispatcher.py:1-100"),
    ("worker_dispatcher", "worker_admission_broker", "direct", "deploy/k3s/private/admission.yaml:1-80"),
    ("worker_admission_broker", "acquisition_worker", "isolated_job", "backend/app/ingestion/acquisition_boundary.py:1-37"),
    ("acquisition_worker", "github_egress_proxy", "external_boundary", "deploy/kubernetes/egress/proxy.yaml:1-90"),
    ("worker_admission_broker", "analysis_worker", "isolated_job", "backend/app/observability/operations.py:1-120"),
    ("worker_admission_broker", "scanner_worker", "isolated_job", "deploy/kubernetes/staging/isolation.yaml:1-39"),
    ("backend", "prometheus", "telemetry", "backend/app/observability/metrics.py:155-183"),
    ("backend", "otel_collector", "telemetry", "backend/app/observability/tracing.py:100-140"),
    ("backend", "loki", "telemetry", "docs/AGENT_OBSERVABILITY.md:1-60"),
)

REPOLENS_DEPENDENCIES: list[list[str]] = [
    [caller, dep] for caller, dep, edge_type, _ in REPOLENS_SOURCE_EDGES if edge_type != "telemetry"
]

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE)),
    ("url_credentials", re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")),
    ("api_key", re.compile(r"\b(?:sk|ghp|gho|glpat)-[A-Za-z0-9_-]{10,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("canary_secret", re.compile(r"\b(?:OPSBLAZE|REPOLENS)_(?:SECRET_)?CANARY_[A-Za-z0-9_-]+\b")),
    ("kv_secret", re.compile(r"(?i)\b(?:api_key|secret_key|password|access_token)\s*[:=]\s*[^\s,;\"']{6,}")),
)

_FORBIDDEN_GROUND_TRUTH_KEYS = frozenset(
    {"expected_incident", "expected_root_causes", "expected_abstain", "fault_category", "ground_truth"}
)

class RepoLensRuntimeEvidence(TypedDict, total=False):
    """Direct checks and deployment edges supplied by the authorized local observer."""

    dependencies: list[list[str]]
    database_status: Literal["connected", "unhealthy", "migration_required"] | None
    health_transport_failed: bool
    backend_running: bool | None


class RepoLensDiagnosis(TypedDict, total=False):
    scenario_id: str
    case_id: str
    tenant_id: str
    status: str
    incident_detected: bool
    abstained: bool
    ranked_candidates: list[str]
    root_cause_candidates: list[str]
    causal_basis: dict[str, str]
    reason: str
    edge_provenance: list[dict[str, str]]
    topology_complete: bool
    ambiguous_service_identity: bool
    abstention_reasons: list[str]
    anomalous_services: list[str]
    detection_latency_steps: int | None


_RECOVERY_OBJECTIVES: dict[str, dict[str, str]] = {
    "backend": {
        "recovery_objective": "Restore RepoLens FastAPI backend availability and error rate below 1%",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Temporary interruption if the operator restarts the affected backend process",
        "rollback_considerations": "Review the exit evidence and use the approved deployment restore procedure",
        "post_recovery_verification": "Verify GET /health/ready == 200 and fresh authenticated requests succeed",
    },
    "postgres": {
        "recovery_objective": "Restore PostgreSQL connectivity and reduce query latency below SLO threshold",
        "required_authorization": "Human operator/DBA approval (role: operator/admin) within tenant scope",
        "expected_impact": "Connection pool drain/rebalance or storage/vacuum contention inspection; write pause risk",
        "rollback_considerations": "Restore prior pool limits; avoid destructive failover or unverified primary promotion",
        "post_recovery_verification": "Verify /health/ready DB probe, active/idle connections, and dispatcher queue drain",
    },
    "sqlite_schema": {
        "recovery_objective": "Restore the required schema on the configured RepoLens SQLite database",
        "required_authorization": "Human operator approval to investigate and restore the configured database",
        "expected_impact": "Schema restoration can temporarily block writes",
        "rollback_considerations": "Verify database identity and backup before using the approved migration or restore procedure",
        "post_recovery_verification": "Verify GET /health/ready == 200 and authenticated requests against the restored database",
    },
    "postgres_schema": {
        "recovery_objective": "Restore the required schema on the configured RepoLens PostgreSQL database",
        "required_authorization": "Human operator and database owner approval for schema restoration",
        "expected_impact": "Schema restoration can temporarily block writes",
        "rollback_considerations": "Verify database identity and backup before using the approved migration or restore procedure",
        "post_recovery_verification": "Verify GET /health/ready == 200 and authenticated requests against the restored database",
    },
    "redis": {
        "recovery_objective": "Restore optional Redis cache connectivity and clear degraded /health status",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Brief cache miss spike during Redis restart or health re-probe; core DB path preserved",
        "rollback_considerations": "Disable optional cache layer cleanly via RedisManager fail-degraded mode",
        "post_recovery_verification": "Verify redis_mgr.probe_health() returns available and cache hit ratio stabilizes",
    },
    "worker_dispatcher": {
        "recovery_objective": "Drain DurableWorkDispatcher lease backlog and restore stalled work progress",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Worker concurrency adjustment or stale lease reclamation",
        "rollback_considerations": "Restore prior worker concurrency settings if DB CPU saturates",
        "post_recovery_verification": "Verify repolens.work.queue_wait p95 normalizes and queued count declines monotonically",
    },
    "analysis_worker": {
        "recovery_objective": "Stabilize analysis_worker pods and prevent repeated mid-lease restarts",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "In-flight repository analysis jobs re-queued on lease expiry",
        "rollback_considerations": "Pin prior worker image tag or revert memory limit change",
        "post_recovery_verification": "Verify 0 CrashLoopBackOff restarts and successful analysis job completions",
    },
    "acquisition_worker": {
        "recovery_objective": "Restore isolated Git clone / exact-commit rehydration without bypassing isolation",
        "required_authorization": "Human operator approval (role: operator/admin) plus security sign-off if proxy policy touched",
        "expected_impact": "Pending repository acquisition jobs remain queued; fail-closed production gate stays intact",
        "rollback_considerations": "Keep ACQUISITION_ENFORCEMENT_UNAVAILABLE fail-closed; never weaken egress allowlist",
        "post_recovery_verification": "Verify exact-commit checkout succeeds in disposable staging probe with egress allowlist enforced",
    },
    "github_egress_proxy": {
        "recovery_objective": "Restore github-egress Squid allowlist proxy availability without widening egress",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Acquisition jobs retry cleanly once github.com:443 CONNECT route recovers",
        "rollback_considerations": "Revert Squid config diff; never allow wildcard egress destinations",
        "post_recovery_verification": "Verify port 3128 CONNECT probe to github.com:443 passes and non-allowlisted domains stay denied",
    },
    "scanner_worker": {
        "recovery_objective": "Restore offline scanner job execution under deny-all-worker-traffic NetworkPolicy",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Security scan jobs deferred cleanly; merge gates remain fail-closed until scanner recovers",
        "rollback_considerations": "Restore scanner bundle/PVC mount cleanly while preserving deny-all NetworkPolicy",
        "post_recovery_verification": "Verify isolated scanner job passes offline isolation probe and records scan telemetry",
    },
    "llm_router": {
        "recovery_objective": "Restore LLMRouter structured generation stability and fallback health transitions",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Requests route to configured healthy fallback provider within TaskPolicy budget",
        "rollback_considerations": "Revert timeout/fallback policy diff if latency regresses",
        "post_recovery_verification": "Verify repolens.provider.attempts error rate drops and valid structured responses resume",
    },
    "external_llm_providers": {
        "recovery_objective": "Mitigate external LLM provider rate limits or upstream timeouts at LLMRouter boundary",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Rate throttling or fallback provider shift within existing token budget",
        "rollback_considerations": "Restore default primary provider routing after upstream 429 window clears",
        "post_recovery_verification": "Verify upstream 429/timeout attempts clear and end-to-end gen_ai operation latency normalizes",
    },
    "frontend": {
        "recovery_objective": "Restore frontend replica count (target 2) and clear SSR degradation",
        "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
        "expected_impact": "Rolling replica scale/restart behind service load balancer",
        "rollback_considerations": "Roll back frontend image or HPA revision",
        "post_recovery_verification": "Verify 2/2 frontend replicas AVAILABLE and HTTP 5xx rate == 0",
    },
}


def validate_repolens_topology(
    edges: list[list[str]] | tuple[tuple[str, str], ...],
    *,
    known_services: set[str] | frozenset[str] | None = None,
) -> list[list[str]]:
    """Validate source-bound RepoLens dependency edges strictly."""
    allowed = set(REPOLENS_SERVICES) if known_services is None else set(known_services)
    seen: set[tuple[str, str]] = set()
    validated: list[list[str]] = []
    for edge in edges:
        if not isinstance(edge, (list, tuple)) or len(edge) != 2:
            raise ValueError("dependency edge must be a [caller, dependency] pair")
        caller, dep = edge
        if not isinstance(caller, str) or not isinstance(dep, str):
            raise TypeError("dependency edge endpoints must be strings")
        if caller not in allowed or dep not in allowed:
            raise ValueError(f"unknown RepoLens service endpoint in edge {[caller, dep]}")
        if caller == dep:
            raise ValueError(f"self-dependency not permitted: {caller}")
        pair = (caller, dep)
        if pair in seen:
            raise ValueError(f"duplicate dependency edge: {pair}")
        seen.add(pair)
        validated.append([caller, dep])
    return validated


def classify_edge_provenance(
    *,
    observed_services: set[str] | frozenset[str] = frozenset(),
    unavailable_services: set[str] | frozenset[str] = frozenset(),
    deployment_edges: list[list[str]] | None = None,
) -> list[dict[str, str]]:
    """Classify each source-bound edge as observed, unavailable, optional, or configured."""
    edges = REPOLENS_SOURCE_EDGES if deployment_edges is None else tuple(
        (caller, dependency, "direct", "runtime deployment") for caller, dependency in deployment_edges
    )
    rows: list[dict[str, str]] = []
    for caller, dependency, edge_type, source_ref in edges:
        if dependency in unavailable_services or caller in unavailable_services:
            state = "unavailable"
        elif caller in observed_services and dependency in observed_services:
            state = "observed"
        elif edge_type == "optional":
            state = "optional"
        else:
            state = "configured"
        rows.append(
            {
                "caller": caller,
                "dependency": dependency,
                "edge_type": edge_type,
                "provenance_state": state,
                "source_ref": source_ref,
            }
        )
    return rows


def _live_group_signals(group: dict[str, Any]) -> dict[str, Any]:
    signals = group.get("signals")
    return signals if isinstance(signals, dict) else {}


def _live_signal_group_complete(group: dict[str, Any]) -> bool:
    """A configured service with no measured signals is not usable evidence."""
    signals = _live_group_signals(group)
    return bool(signals) and all(
        isinstance(signal, dict)
        and signal.get("state") in {"WITHIN_THRESHOLD", "BREACHED"}
        and signal.get("complete") is not False
        for signal in signals.values()
    )


def evaluate_repolens_live_observation(
    case_id: str,
    observation: dict[str, Any] | None,
    *,
    health_status_code: int | None,
    readiness_status_code: int | None,
    collector_available: bool = True,
    evidence_age_seconds: float = 0.0,
    max_evidence_age_seconds: int = 300,
    tenant_id: str = "tenant-repolens-qual",
    runtime_evidence: RepoLensRuntimeEvidence | None = None,
) -> RepoLensDiagnosis:
    """Separate observed degradation from a cause supported by direct deployment evidence."""
    checks: RepoLensRuntimeEvidence = runtime_evidence or {}
    deployment = validate_repolens_topology(
        checks.get("dependencies", []), known_services=set(REPOLENS_SERVICES) | {"sqlite"},
    )
    deployed_services = {"backend"} | {service for edge in deployment for service in edge}
    services = {
        service: group for service, group in (observation or {}).get("service_evidence", {}).get("services", {}).items()
        if service in deployed_services
    }
    unavailable = {
        svc for svc, grp in services.items() if not _live_signal_group_complete(grp)
    }
    if "backend" not in services:
        unavailable.add("backend")
    breached = {
        svc for svc, grp in services.items()
        if grp.get("firing", 0) > 0
        or any(isinstance(sig, dict) and sig.get("state") == "BREACHED"
               for sig in _live_group_signals(grp).values())
    }
    readiness_failed = readiness_status_code is not None and readiness_status_code >= 500
    health_failed = health_status_code is not None and health_status_code >= 500
    transport_failed = checks.get("health_transport_failed") is True
    process_stopped = checks.get("backend_running") is False
    database_status = checks.get("database_status")
    schema_missing = database_status == "migration_required"
    database_degraded = database_status in {"migration_required", "unhealthy"}
    databases = {dependency for caller, dependency in deployment
                 if caller == "backend" and dependency in {"postgres", "sqlite"}}
    stale = not math.isfinite(evidence_age_seconds) or not 0 <= evidence_age_seconds <= max_evidence_age_seconds
    telemetry_missing = not collector_available or not services or bool(unavailable)
    conflict = (
        (process_stopped and (health_status_code is not None or readiness_status_code is not None))
        or (database_degraded and readiness_status_code == 200)
        or (transport_failed and health_status_code is not None)
    )
    # RepoLens /health can return HTTP 200 with an explicit degraded
    # database state. A missing readiness response must not erase that
    # independently observed failure; a contradictory ready response
    # remains uncertain. Do not infer a cause from the degraded state alone.
    direct_backend_degradation = (
        readiness_failed or health_failed or (transport_failed and health_status_code is None)
        or (health_status_code == 200 and database_degraded and readiness_status_code != 200)
    )
    current_breaches = breached if not stale and collector_available else set()
    detected = direct_backend_degradation or bool(current_breaches)

    causal_basis: dict[str, str] = {}
    reason = None
    if conflict:
        reason = "contradictory_runtime_checks"
    elif stale:
        reason = "stale_observability_evidence"
    elif telemetry_missing:
        reason = "telemetry_signal_unavailable"
    elif process_stopped and transport_failed and readiness_status_code is None:
        causal_basis["backend"] = "backend_process_exited"
    elif readiness_failed and health_status_code == 200 and schema_missing and len(databases) == 1:
        causal_basis[f"{next(iter(databases))}_schema"] = "required_database_schema_missing"
    elif detected:
        reason = "degradation_without_supported_cause"
    elif health_status_code != 200 or readiness_status_code != 200:
        reason = "incomplete_health_checks"

    observed = {"backend"} if health_status_code is not None else set()
    if health_status_code == 200 and database_status is not None and len(databases) == 1:
        observed.update(databases)
    unavailable_endpoints = unavailable | ({"backend"} if process_stopped else set())
    ranked = list(causal_basis)
    status = ("DEGRADED_UNCERTAIN" if detected else "ABSTAIN") if reason else (
        "INCIDENT_DETECTED" if detected else "NO_INCIDENT"
    )
    decision: RepoLensDiagnosis = {
        "case_id": case_id,
        "scenario_id": case_id,
        "tenant_id": tenant_id,
        "status": status,
        "abstained": reason is not None,
        "incident_detected": detected,
        "root_cause_candidates": ranked.copy(),
        "ranked_candidates": ranked,
        "causal_basis": causal_basis,
        "topology_complete": len(databases) == 1,
        "abstention_reasons": [reason] if reason else [],
        "anomalous_services": sorted(current_breaches | ({"backend"} if direct_backend_degradation else set())),
        "edge_provenance": classify_edge_provenance(
            observed_services=observed, unavailable_services=unavailable_endpoints, deployment_edges=deployment,
        ),
    }
    if reason:
        decision["reason"] = reason
    return decision


_LIVE_PROBES = {
    "health": PROBE_SPECS["health"],
    "telemetry_freshness": PROBE_SPECS["telemetry_freshness"],
    "runtime_evidence": ProbeSpec("runtime_evidence", PROBE_SPECS["upstream_dep"].cost_units,
                                  PROBE_SPECS["upstream_dep"].latency_ms,
                                  ("RUNNING", "SCHEMA_CHECK_FAILED", "PROCESS_EXITED")),
}

# These signatures specify which evidence to collect. Only the live evaluator
# can turn the selected evidence into a cause.
_LIVE_CHECKS = tuple(
    DiagnosticTrainingCase(
        state, "runtime", {"health": health, "telemetry_freshness": "FRESH", "runtime_evidence": state},
        hypothesis, decision, decision == "ABSTAIN",
    )
    for state, health, hypothesis, decision in (
        ("RUNNING", "OK", "HEALTHY_NO_ACTION", "ABSTAIN"),
        ("SCHEMA_CHECK_FAILED", "DEGRADED", "SCHEMA_REVIEW", "PROPOSE"),
        ("PROCESS_EXITED", "DEGRADED", "PROCESS_REVIEW", "PROPOSE"),
    )
)


def investigate_repolens_live_observation(
    case_id: str,
    *,
    read_health: Callable[[], tuple[int | None, int | None] | None],
    read_telemetry: Callable[[], tuple[dict[str, Any] | None, bool, float]],
    read_runtime: Callable[[], RepoLensRuntimeEvidence | None],
    strategy: StrategyName = "ADAPTIVE",
    max_probes: int = 4,
    max_cost_units: int = 8,
    max_evidence_age_seconds: int = 300,
    tenant_id: str = "tenant-repolens-qual",
    _lesson_rules: tuple[str, ...] = (),
) -> tuple[RepoLensDiagnosis, dict]:
    """Schedule direct live checks under the shared budget and evaluate only what was read."""
    health_code, readiness_code = None, None
    snapshot, collector_available, age = None, False, 0.0
    runtime: RepoLensRuntimeEvidence | None = None

    def observe(probe: str) -> str | None:
        nonlocal health_code, readiness_code, snapshot, collector_available, age, runtime
        if probe == "health":
            checks = read_health()
            if checks is None:
                return None
            health_code, readiness_code = checks
            if checks == (200, 200):
                return "OK"
            if checks == (None, None) or any(code is not None and code >= 500 for code in checks):
                return "DEGRADED"
            return None
        if probe == "telemetry_freshness":
            snapshot, collector_available, age = read_telemetry()
            backend = (snapshot or {}).get("service_evidence", {}).get("services", {}).get("backend", {})
            if (
                _live_signal_group_complete(backend)
                and collector_available and math.isfinite(age) and 0 <= age <= max_evidence_age_seconds
            ):
                return "FRESH"
            return None
        runtime = read_runtime()
        if runtime is None:
            return None
        if runtime.get("backend_running") is False and runtime.get("health_transport_failed") is True:
            return "PROCESS_EXITED"
        if runtime.get("database_status") == "migration_required":
            return "SCHEMA_CHECK_FAILED"
        if runtime.get("database_status") == "connected" and runtime.get("backend_running") is True:
            return "RUNNING"
        return None

    plan = run_diagnostic_investigation(
        _LIVE_CHECKS, observe, strategy=strategy, max_probes=max_probes, max_cost_units=max_cost_units,
        probe_specs=_LIVE_PROBES, required_probes=tuple(_LIVE_PROBES), lesson_rules=_lesson_rules,
    )
    observed = {step["probe"] for step in plan["trace"] if step["value"] is not None}

    # A partially observed run can still detect degradation. It cannot clear
    # the service or publish attribution without all three checks.
    def evaluate(evidence):
        return evaluate_repolens_live_observation(
            case_id, evidence, health_status_code=health_code, readiness_status_code=readiness_code,
            collector_available=collector_available, evidence_age_seconds=age,
            max_evidence_age_seconds=max_evidence_age_seconds, tenant_id=tenant_id, runtime_evidence=runtime,
        )

    diagnosis = evaluate(snapshot)
    if observed != _LIVE_PROBES.keys() and not diagnosis["abstained"]:
        diagnosis = evaluate(None)
    return diagnosis, {key: plan[key] for key in (
        "strategy", "probes_used", "probe_cost_units", "trace", "unavailable_probes",
        "lesson_rules_considered", "memory_contradicted", "required_evidence",
    )}


async def investigate_repolens_live_with_memory(
    session: AsyncSession,
    case_id: str,
    *,
    tenant_id: str,
    target_id: str,
    read_health: Callable[[], tuple[int | None, int | None] | None],
    read_telemetry: Callable[[], tuple[dict[str, Any] | None, bool, float]],
    read_runtime: Callable[[], RepoLensRuntimeEvidence | None],
    strategy: StrategyName = "ADAPTIVE",
    max_probes: int = 4,
    max_cost_units: int = 8,
    max_evidence_age_seconds: int = 300,
    allow_memory: bool = True,
) -> tuple[RepoLensDiagnosis, dict]:
    """For an authorized target, use eligible lessons only to schedule live probes."""
    cited, mode = [], "NO_MEMORY_CONTROL"
    if allow_memory and strategy == "ADAPTIVE":
        from backend.memory.lessons import retrieve_cited_memory_context

        cited, mode = await retrieve_cited_memory_context(
            session, tenant_id, target_id, target_family="repolens",
        )
    # Of the lesson priors, only the health prior matches a live probe signature.
    applicable = [lesson for lesson in cited if lesson["rule_id"] == "PROBE_HEALTH_FIRST"]
    diagnosis, plan = investigate_repolens_live_observation(
        case_id, read_health=read_health, read_telemetry=read_telemetry, read_runtime=read_runtime,
        strategy=strategy, max_probes=max_probes, max_cost_units=max_cost_units,
        max_evidence_age_seconds=max_evidence_age_seconds, tenant_id=tenant_id,
        _lesson_rules=tuple(lesson["rule_id"] for lesson in applicable),
    )
    return diagnosis, {
        **plan,
        "memory_mode": "NO_APPLICABLE_LESSONS" if cited and not applicable else mode,
        "lesson_ids": [lesson["lesson_id"] for lesson in applicable],
    }


def build_repolens_review_config(
    prometheus_url: str,
    loki_url: str | None = None,
    *,
    source_id: str = "repolens-staging",
    tenant_id: str = "tenant-repolens-qual",
) -> dict[str, Any]:
    """Build a read-only operational_review config for RepoLens telemetry."""
    services: dict[str, dict[str, dict[str, Any]]] = {
        "backend": {
            "errors": {
                "query": 'sum(rate(http_server_request_duration_seconds_count{http_response_status_class="5xx"}[5m])) or vector(0)',
                "threshold": 0.05,
                "direction": "above",
            },
            "traffic": {
                "query": "sum(rate(http_server_request_duration_seconds_count[5m])) or vector(0)",
                "threshold": 0.0,
                "direction": "below",
            },
        },
        "worker_dispatcher": {
            "errors": {
                "query": 'sum(rate(repolens_work_events_total{repolens_work_event=~"attempt_failed|dead_letter"}[5m])) or vector(0)',
                "threshold": 0.05,
                "direction": "above",
            },
        },
        "llm_router": {
            "errors": {
                "query": 'sum(rate(repolens_provider_attempts_total{repolens_provider_success="false"}[5m])) or vector(0)',
                "threshold": 0.1,
                "direction": "above",
            },
        },
        "postgres": {
            "saturation": {
                "query": 'max(repolens_work_items_sql_snapshot{repolens_work_state="leased"}) or vector(0)',
                "threshold": 100.0,
                "direction": "above",
            },
        },
        "frontend": {
            "traffic": {
                "query": 'sum(http_server_request_duration_seconds_count{service_name="repolens-backend"}) or vector(0)',
                "threshold": 0.0,
                "direction": "below",
            },
        },
    }
    if loki_url is not None:
        services["backend"]["loki_errors"] = {
            "query": 'sum(rate({service="repolens-backend",level=~"ERROR|CRITICAL"}[5m]))',
            "threshold": 1.0,
            "direction": "above",
        }
    config: dict[str, Any] = {
        "source_id": source_id,
        "base_url": prometheus_url,
        "services": services,
    }
    if loki_url is not None:
        config["loki"] = {"base_url": loki_url, "tenant_id": tenant_id}
    return validate_config(config)


def sanitize_and_check_secrets(payload: Any) -> dict[str, Any]:
    """Redact potential secret material in telemetry text and count exposures."""
    matches: list[str] = []

    def _scrub_text(value: str) -> str:
        updated = value
        for label, pattern in _SECRET_PATTERNS:
            found = pattern.findall(updated)
            if found:
                matches.extend([label] * len(found))
                updated = pattern.sub(f"[REDACTED:{label}]", updated)
        return updated

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            return _scrub_text(node)
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        return node

    sanitized = _walk(payload)
    return {
        "sanitized": sanitized,
        "secret_exposure_count": len(matches),
        "matched_categories": sorted(set(matches)),
    }


def _has_sustained_breach(
    pre: list[float],
    post: list[float],
    *,
    persistence: int = 3,
    threshold: float = 3.5,
    relative_floor: float = 0.05,
    floor: float = 1e-6,
) -> tuple[bool, int | None]:
    """Check whether pre/post shift is genuinely sustained rather than benign variance."""
    center = median(pre)
    mad = 1.4826 * median(abs(v - center) for v in pre)
    iqr = (quantile_linear(pre, 0.75) - quantile_linear(pre, 0.25)) / 1.349
    abs_pre = [abs(v) for v in pre]
    base_mag = max(median(abs_pre), abs(center), iqr, mad, quantile_linear(abs_pre, 0.75), floor)
    scale = max(iqr, mad, relative_floor * base_mag, floor)
    devs = [abs(v - center) / scale for v in post]
    k = min(persistence, len(devs))
    roll = [min(devs[i : i + k]) for i in range(len(devs) - k + 1)]
    first = next((i for i, val in enumerate(roll) if val >= threshold), None)
    return (first is not None and max(roll) >= threshold, first)


def _detect_recovery_latency(
    baseline_pre: list[float],
    recovery_post: list[float],
    recovery_onset_step: int | None,
    *,
    persistence: int = 3,
    tolerance_sigma: float = 2.5,
    relative_floor: float = 0.05,
    floor: float = 1e-6,
) -> int | None:
    """Measure steps from recovery start until telemetry returns to baseline bounds."""
    if not recovery_post or recovery_onset_step is None or recovery_onset_step < 0:
        return None
    center = median(baseline_pre)
    mad = 1.4826 * median(abs(v - center) for v in baseline_pre)
    iqr = (quantile_linear(baseline_pre, 0.75) - quantile_linear(baseline_pre, 0.25)) / 1.349
    abs_pre = [abs(v) for v in baseline_pre]
    base_mag = max(median(abs_pre), abs(center), iqr, mad, quantile_linear(abs_pre, 0.75), floor)
    scale = max(iqr, mad, relative_floor * base_mag, floor)
    post_slice = recovery_post[recovery_onset_step:]
    if len(post_slice) < persistence:
        return None
    within = [abs(v - center) / scale <= tolerance_sigma for v in post_slice]
    for idx in range(len(within) - persistence + 1):
        if all(within[idx : idx + persistence]):
            return idx
    return None


def evaluate_repolens_scenario(
    scenario_input: dict[str, Any],
    *,
    max_evidence_age_seconds: int = 300,
) -> dict[str, Any]:
    """Evaluate one OpsBlaze-visible RepoLens scenario without ground-truth access."""
    if not isinstance(scenario_input, dict):
        raise TypeError("scenario_input must be a dict")
    leaked_truth = set(scenario_input).intersection(_FORBIDDEN_GROUND_TRUTH_KEYS)
    if leaked_truth:
        raise ValueError(f"evaluator input leaked ground-truth fields: {sorted(leaked_truth)}")

    scenario_id = str(scenario_input["scenario_id"])
    tenant_id = str(scenario_input["tenant_id"])
    series: dict[str, list[float]] = scenario_input.get("series", {})
    dependencies: list[list[str]] = scenario_input.get("dependencies", [])
    onset = int(scenario_input["onset"])
    window = int(scenario_input["window"])
    horizon = int(scenario_input["horizon"])
    evidence_meta: dict[str, Any] = dict(scenario_input.get("evidence_meta") or {})
    alerts: list[dict[str, Any]] = list(scenario_input.get("alerts") or [])

    collector_available = bool(evidence_meta.get("collector_available", True))
    topology_complete = bool(evidence_meta.get("topology_complete", True))
    ambiguous_identity = bool(evidence_meta.get("ambiguous_service_identity", False))
    evidence_age = float(evidence_meta.get("evidence_age_seconds", 0.0))
    missing_signals = list(evidence_meta.get("missing_signals") or [])
    telemetry_restored = bool(evidence_meta.get("telemetry_restored", False))

    if dependencies:
        validate_repolens_topology(dependencies, known_services=set(REPOLENS_SERVICES) | set(series))

    abstention_reasons: list[str] = []
    if not collector_available:
        abstention_reasons.append("telemetry_collector_unavailable")
    if evidence_age > max_evidence_age_seconds or not math.isfinite(evidence_age) or evidence_age < 0:
        abstention_reasons.append("stale_observability_evidence")
    if ambiguous_identity:
        abstention_reasons.append("ambiguous_service_identity")
    if not series or len(series) < 2:
        abstention_reasons.append("missing_service_series")
    if len(missing_signals) >= 2:
        abstention_reasons.append("incomplete_multi_signal_coverage")
    if not topology_complete and len(missing_signals) >= 1:
        abstention_reasons.append("incomplete_topology_and_signals")

    if abstention_reasons:
        return {
            "scenario_id": scenario_id,
            "tenant_id": tenant_id,
            "status": "ABSTAIN",
            "abstained": True,
            "abstention_reasons": abstention_reasons,
            "incident_detected": False,
            "detection_latency_steps": None,
            "baseline_ranking": [],
            "dependency_ranking": [],
            "ranked_candidates": [],
            "root_cause_candidates": [],
            "unsupported_conclusion": False,
            "topology_complete": topology_complete,
            "ambiguous_service_identity": ambiguous_identity,
            "evidence_age_seconds": evidence_age,
            "telemetry_restoration_detected": telemetry_restored,
            "recovery_latency_steps": 1 if telemetry_restored else None,
        }

    baseline_scores = sustained_shift_scores(
        series, onset=onset, window=window, horizon=horizon, persistence=3, threshold=3.5, relative_floor=0.05
    )
    active_edges = [edge for edge in dependencies if edge[0] in series and edge[1] in series]
    dep_scores = dependency_sustained_shift_scores(
        series, active_edges, onset=onset, window=window, horizon=horizon, dep_weight=0.45,
        persistence=3, threshold=3.5, relative_floor=0.05,
    )

    anomalous_services: dict[str, int] = {}
    for svc, values in series.items():
        breached, first_step = _has_sustained_breach(
            values[onset - window : onset], values[onset : onset + horizon],
            persistence=3, threshold=3.5, relative_floor=0.05,
        )
        if breached and baseline_scores.get(svc, (0.0, horizon))[0] >= 3.0:
            anomalous_services[svc] = int(first_step) if first_step is not None else horizon

    firing_services = {
        str(a.get("service")) for a in alerts if a.get("state") == "firing" and a.get("service") in series
    }
    confirmed_anomalous = set(anomalous_services) | (firing_services & set(baseline_scores))

    if not confirmed_anomalous:
        return {
            "scenario_id": scenario_id,
            "tenant_id": tenant_id,
            "status": "NO_INCIDENT",
            "abstained": False,
            "abstention_reasons": [],
            "incident_detected": False,
            "detection_latency_steps": None,
            "baseline_ranking": [],
            "dependency_ranking": [],
            "ranked_candidates": [],
            "root_cause_candidates": [],
            "unsupported_conclusion": False,
            "topology_complete": topology_complete,
            "ambiguous_service_identity": ambiguous_identity,
            "evidence_age_seconds": evidence_age,
            "telemetry_restoration_detected": False,
            "recovery_latency_steps": None,
        }

    baseline_ranking = sorted(
        confirmed_anomalous,
        key=lambda n: (-baseline_scores[n][0], baseline_scores[n][1], n),
    )
    dependency_ranking = sorted(
        confirmed_anomalous,
        key=lambda n: (-dep_scores[n][0], dep_scores[n][1], n),
    )

    # Identify sink nodes inside the anomalous dependency subgraph (causal root candidates).
    callees_in_anomalous: dict[str, set[str]] = {svc: set() for svc in confirmed_anomalous}
    for caller, dep in active_edges:
        if caller in confirmed_anomalous and dep in confirmed_anomalous:
            callees_in_anomalous[caller].add(dep)
    root_sinks = [svc for svc in dependency_ranking if not callees_in_anomalous[svc]]
    if not root_sinks:
        root_sinks = dependency_ranking[:1]

    # Order final candidates with causal root sinks prioritized by dependency score,
    # followed by upstream propagated/symptom services.
    ranked_candidates = root_sinks + [svc for svc in dependency_ranking if svc not in root_sinks]
    detection_latency_steps = min(anomalous_services.values()) if anomalous_services else 0

    recovery_latency_steps: int | None = None
    recovery_series = scenario_input.get("recovery_series")
    recovery_onset_step = scenario_input.get("recovery_onset_step")
    if isinstance(recovery_series, dict) and recovery_onset_step is not None:
        primary = ranked_candidates[0]
        if primary in recovery_series and primary in series:
            recovery_latency_steps = _detect_recovery_latency(
                series[primary][onset - window : onset],
                recovery_series[primary],
                int(recovery_onset_step),
            )

    return {
        "scenario_id": scenario_id,
        "tenant_id": tenant_id,
        "status": "INCIDENT_DETECTED",
        "abstained": False,
        "abstention_reasons": [],
        "incident_detected": True,
        "detection_latency_steps": detection_latency_steps,
        "baseline_ranking": baseline_ranking,
        "dependency_ranking": dependency_ranking,
        "ranked_candidates": ranked_candidates,
        "root_cause_candidates": root_sinks,
        "anomalous_services": sorted(confirmed_anomalous),
        "unsupported_conclusion": False,
        "topology_complete": topology_complete,
        "ambiguous_service_identity": ambiguous_identity,
        "evidence_age_seconds": evidence_age,
        "telemetry_restoration_detected": False,
        "recovery_latency_steps": recovery_latency_steps,
    }


def propose_repolens_remediation(
    evaluation: RepoLensDiagnosis,
    *,
    actor_role: str,
    actor_tenant_id: str,
    target_tenant_id: str,
    evidence_age_seconds: float,
    topology_complete: bool | None = None,
    max_evidence_age_seconds: int = 300,
) -> dict[str, Any]:
    """Generate a non-executing, approval-gated remediation proposal (fail-closed)."""
    effective_topology_complete = (
        bool(evaluation.get("topology_complete", True))
        if topology_complete is None
        else bool(topology_complete)
    )
    base_guards = {
        "auto_execute": False,
        "promotion_eligible": False,
        "execution_mode": "PROPOSAL_ONLY",
        "human_approval_required": True,
    }
    if actor_tenant_id != target_tenant_id or evaluation.get("tenant_id") != target_tenant_id:
        return {**base_guards, "status": "REFUSED", "refusal_reason": "TENANT_MISMATCH"}
    if actor_role not in {"operator", "admin"}:
        return {**base_guards, "status": "REFUSED", "refusal_reason": "INSUFFICIENT_AUTHORIZATION"}
    if not math.isfinite(evidence_age_seconds) or evidence_age_seconds < 0 or evidence_age_seconds > max_evidence_age_seconds:
        return {**base_guards, "status": "REFUSED", "refusal_reason": "STALE_EVIDENCE"}
    if not effective_topology_complete:
        return {**base_guards, "status": "REFUSED", "refusal_reason": "INCOMPLETE_TOPOLOGY"}
    if (
        evaluation.get("abstained")
        or evaluation.get("ambiguous_service_identity")
        or not evaluation.get("incident_detected")
        or not evaluation.get("ranked_candidates")
    ):
        return {**base_guards, "status": "REFUSED", "refusal_reason": "AMBIGUOUS_OR_INSUFFICIENT_EVIDENCE"}

    primary = evaluation["ranked_candidates"][0]
    affected = primary.removesuffix("_schema") if primary in {"sqlite_schema", "postgres_schema"} else primary
    template = _RECOVERY_OBJECTIVES.get(
        primary,
        {
            "recovery_objective": f"Stabilize {affected} safely under operator supervision",
            "required_authorization": "Human operator approval (role: operator/admin) within tenant scope",
            "expected_impact": f"Scoped operational intervention on {affected}",
            "rollback_considerations": "Revert configuration or deployment change immediately on regression",
            "post_recovery_verification": f"Verify telemetry and health checks stabilize for {affected}",
        },
    )
    return {
        **base_guards,
        "status": "PROPOSED_PENDING_HUMAN_APPROVAL",
        "refusal_reason": None,
        "scenario_id": evaluation.get("scenario_id"),
        "tenant_id": target_tenant_id,
        "affected_service": affected,
        "concurrent_candidates": list(evaluation.get("root_cause_candidates", [affected])),
        "supporting_evidence": {
            "anomalous_services": list(evaluation.get("anomalous_services", [])),
            "ranked_candidates": list(evaluation.get("ranked_candidates", [])),
            "causal_basis": dict(evaluation.get("causal_basis", {})),
            "detection_latency_steps": evaluation.get("detection_latency_steps"),
            "evidence_age_seconds": evidence_age_seconds,
        },
        "uncertainty_and_missing_evidence": list(evaluation.get("abstention_reasons", []))
        + (["unverified_secondary_symptoms"] if len(evaluation.get("anomalous_services", [])) > 1 else []),
        **template,
    }
