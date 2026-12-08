"""Governed runtime bridge connecting Temporal investigation to the causal intelligence engine.

Design guarantees:
- Every observation goes through `invoke_operational_probe` (allowlisted, budgeted, capability-gated,
  redacted, SHA-256 hashed, persisted to PostgreSQL `Evidence` + `ProbeCall`, and replay-safe).
- Validated experience memory is retrieved solely through `backend.memory.lessons.retrieve_active_lessons`
  (preserving tenant/incident consent epoch, verified latest outcome, expiry, and revocation checks).
- Every persisted `Evidence` row is re-verified from PostgreSQL before entering `analyze_operational_evidence`.
- Never creates an `IncidentPlan` for external execution and never authorizes external effects;
  returns `"ABSTAINED"` so `IncidentWorkflow` projects `NEEDS_REVIEW` for human operator inspection.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.adapters.simulator import utc
from backend.investigator.baseline import _write_step_tx
from backend.investigator.causal_engine import (
    InvestigationReport,
    analyze_operational_evidence,
)
from backend.investigator.evidence_model import (
    OperationalEvidenceRecord,
    build_evidence_record,
)
from backend.models import DecisionAssessment, Evidence, Incident
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_gateway import (
    OPS_SOURCE_VERSION,
    invoke_operational_probe,
)
from backend.probes.operational_targets import (
    OperationalTargetConfig,
    get_operational_target,
)
from backend.settings import get_settings

CAUSAL_MODEL_ID = "causal-engine-v1"
CAUSAL_FEATURE_VERSION = "operational-causal-v1"
CAUSAL_THRESHOLD_VERSION = "UNCALIBRATED-causal-gates-v1"

FIXED_OPS_PROBE_ORDER: tuple[str, ...] = (
    "ops.health",
    "ops.logs",
    "ops.resources",
    "ops.config",
    "ops.dependencies",
    "ops.postgres",
)

# Maps validated allowlisted lesson rules to adaptive probe priority hints.
# Memory hints only guide probe ordering; fresh evidence always decides outcomes.
_LESSON_PROBE_HINTS: dict[str, tuple[str, ...]] = {
    "CHECK_VERSION": ("ops.config", "ops.dependencies"),
    "PROBE_HEALTH_FIRST": ("ops.dependencies", "ops.postgres"),
    "ESCALATE_UNCERTAIN": ("ops.dependencies",),
}


def _evidence_rows_to_records(
    rows: list[Evidence],
    *,
    now: datetime,
) -> tuple[list[OperationalEvidenceRecord], list[str]]:
    """Convert persisted PostgreSQL Evidence rows into verified OperationalEvidenceRecords."""
    records: list[OperationalEvidenceRecord] = []
    corrupted_ids: list[str] = []

    for row in rows:
        ev_id = str(row.id)
        if hashlib.sha256(row.redacted_excerpt.encode("utf-8")).hexdigest() != row.sha256:
            corrupted_ids.append(ev_id)
            continue
        obs_at = utc(row.observed_at)
        try:
            body = json.loads(row.redacted_excerpt)
        except ValueError:
            corrupted_ids.append(ev_id)
            continue
        if not isinstance(body, dict):
            corrupted_ids.append(ev_id)
            continue

        if row.validity != "VALID":
            kind_map = {
                "ops.health": "service_health",
                "ops.dependencies": "service_dependencies",
                "ops.postgres": "postgresql_observation",
                "ops.config": "deployment_config_change",
                "ops.resources": "resource_queue_metrics",
                "ops.logs": "application_logs",
            }
            sk = kind_map.get(row.source)
            if sk is not None:
                records.append(build_evidence_record(
                    evidence_id=ev_id,
                    source_kind=sk,  # type: ignore[arg-type]
                    target_service=row.target_id,
                    source_id=row.source,
                    source_version=row.source_version,
                    observed_at=obs_at,
                    availability="UNAVAILABLE",
                    payload={"status": "UNAVAILABLE"},
                ))
            continue

        kind = body.get("kind")
        if kind == "service_health" and isinstance(body.get("services"), dict):
            for svc, info in sorted(body["services"].items()):
                if not isinstance(info, dict):
                    continue
                body_fields: dict[str, Any] = {}
                if info.get("db"):
                    body_fields["database"] = info["db"]
                if info.get("dep"):
                    body_fields["dependency"] = info["dep"]
                if info.get("e"):
                    body_fields["error"] = info["e"]
                records.append(build_evidence_record(
                    evidence_id=ev_id,
                    source_kind="service_health",
                    target_service=str(svc),
                    source_id=row.source,
                    source_version=row.source_version,
                    observed_at=obs_at,
                    payload={
                        "status_code": info.get("code"),
                        "healthy": bool(info.get("ok")),
                        "latency_ms": 0.0,
                        "transport_error": info.get("err"),
                        "body_fields": body_fields,
                    },
                ))
        elif kind == "service_dependencies" and isinstance(body.get("edges"), list):
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="service_dependencies",
                target_service=row.target_id,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                payload={"edges": body["edges"]},
            ))
        elif kind == "postgresql_observation":
            svc = str(body.get("service") or "postgres")
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="postgresql_observation",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                payload={
                    "reachable": True,
                    "contended": not bool(body.get("ok", True)),
                    "lock_waiting_queries": int(body.get("lock_wait", 0)),
                    "ungranted_locks": int(body.get("ungranted", 0)),
                    "max_lock_wait_seconds": float(body.get("max_wait_s", 0.0)),
                    "connection_utilization": float(body.get("util", 0.0)),
                },
            ))
        elif kind == "deployment_config_change":
            svc = str(body.get("service") or row.target_id)
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="deployment_config_change",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                payload={
                    "change_detected": bool(body.get("changed", False)),
                    "change_type": "config",
                    "from_version": body.get("from"),
                    "to_version": body.get("to"),
                    "config_mismatch": bool(body.get("mismatch", False)),
                    "changed_at": obs_at.isoformat() if body.get("changed") else None,
                },
            ))
        elif kind == "resource_queue_metrics":
            svc = str(body.get("service") or row.target_id)
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="resource_queue_metrics",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                payload={
                    "cpu_utilization": 0.0,
                    "memory_utilization": 0.0,
                    "pool_utilization": float(body.get("pool", 0.0)),
                    "queue_depth": int(body.get("qdepth", 0)),
                    "queue_wait_ms": float(body.get("qwait_ms", 0.0)),
                    "saturated": bool(body.get("sat", False)),
                },
            ))
        elif kind == "application_logs":
            svc = str(body.get("service") or row.target_id)
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="application_logs",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                payload={
                    "total_lines": int(body.get("total", 0)),
                    "error_count": int(body.get("errors", 0)),
                    "error_ratio": float(body.get("ratio", 0.0)),
                    "error_categories": dict(body.get("cats") or {}),
                    "first_error_timestamp": None,
                },
            ))
    return records, corrupted_ids


def _report_to_workbench_hypotheses(report: InvestigationReport) -> list[dict[str, Any]]:
    """Translate InvestigationReport into bounded HypothesisStep.competing_hypotheses JSON."""
    recs_by_key = {
        (rec.target_service, rec.fault_class): {
            "target_service": rec.target_service,
            "fault_class": rec.fault_class,
            "action_objective": rec.action_objective,
            "supporting_evidence_ids": list(rec.supporting_evidence_ids),
            "required_authorization": rec.required_authorization,
            "rollback_plan": rec.rollback_plan,
            "postcondition_checks": list(rec.postcondition_checks),
            "auto_execute": False,
        }
        for rec in report.recommendations
    }
    out: list[dict[str, Any]] = []
    seen_causes: set[tuple[str, str]] = set()
    for hyp in report.hypotheses:
        key = (hyp.service, hyp.fault_class)
        if key in seen_causes:
            continue
        seen_causes.add(key)
        status = (
            "SUPPORTED" if hyp.role in {"ROOT_CAUSE", "CONTRIBUTING_FACTOR"}
            else ("CANDIDATE" if hyp.role == "SYMPTOM" else "REFUTED")
        )
        entry: dict[str, Any] = {
            "cause": hyp.fault_class,
            "service": hyp.service,
            "role": hyp.role,
            "status": status,
            "supporting_evidence_ids": list(hyp.supporting_evidence_ids),
            "counter_evidence_ids": list(hyp.contradictory_evidence_ids),
            "score": int(min(100, round(hyp.ordinal_score * 10))),
        }
        if key in recs_by_key:
            entry["recommendation"] = recs_by_key[key]
        out.append(entry)
    return out


def _select_adaptive_queue(
    health_excerpt: str,
    target_cfg: OperationalTargetConfig,
    lesson_rules: list[str],
) -> list[str]:
    """Choose highest-information read-only operational probes from health clues + validated memory."""
    queue: list[str] = []

    # 1. Inspect fresh health clues first.
    try:
        parsed = json.loads(health_excerpt)
    except ValueError:
        parsed = {}
    services = parsed.get("services") if isinstance(parsed, dict) else {}
    has_db_hint = False
    has_cfg_hint = False
    has_res_hint = False
    has_dep_hint = False
    if isinstance(services, dict):
        for info in services.values():
            if not isinstance(info, dict):
                continue
            if str(info.get("db", "")).lower() in {"unhealthy", "contended", "timeout", "migration_required"}:
                has_db_hint = True
            err_s = str(info.get("e", "")).lower()
            if "config" in err_s or "mismatch" in err_s:
                has_cfg_hint = True
            if "queue" in err_s or "overload" in err_s or "pool" in err_s:
                has_res_hint = True
            if info.get("err") or str(info.get("dep", "")).lower() in {"unavailable", "down", "error"}:
                has_dep_hint = True

    if has_cfg_hint and target_cfg.config_endpoint:
        queue.append("ops.config")
    if has_db_hint and target_cfg.postgres_service:
        queue.append("ops.postgres")
    if has_res_hint and target_cfg.resources_endpoint:
        queue.append("ops.resources")
    if has_dep_hint and target_cfg.dependencies:
        queue.append("ops.dependencies")

    # 2. Apply validated, consent-checked memory hints for probe prioritization (never overrides fresh evidence).
    for rule in lesson_rules:
        for probe_id in _LESSON_PROBE_HINTS.get(rule, ()):
            if probe_id not in queue:
                queue.append(probe_id)

    # 3. Structural fallback order (cheap dependency/config before heavier DB/resource/logs).
    for probe_id in ("ops.dependencies", "ops.postgres", "ops.config", "ops.resources", "ops.logs"):
        if probe_id not in queue:
            queue.append(probe_id)

    # Filter to probes actually configured on this authorized target.
    available: list[str] = []
    for p in queue:
        if p == "ops.dependencies" and target_cfg.dependencies:
            available.append(p)
        elif p == "ops.postgres" and target_cfg.postgres_service:
            available.append(p)
        elif p == "ops.config" and target_cfg.config_endpoint:
            available.append(p)
        elif p == "ops.resources" and target_cfg.resources_endpoint:
            available.append(p)
        elif p == "ops.logs" and target_cfg.logs_endpoint:
            available.append(p)
    return available


async def _record_operational_assessment(
    session: AsyncSession,
    tenant_id: str,
    incident_id: UUID,
    step_no: int,
    evidence_ids: list[str],
    reason: str,
) -> DecisionAssessment | None:
    """Persist an immutable ABSTAINED DecisionAssessment (external execution stays disabled)."""
    canonical = json.dumps(evidence_ids, separators=(",", ":"), sort_keys=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    existing = await session.scalar(
        select(DecisionAssessment).where(
            DecisionAssessment.incident_id == incident_id,
            DecisionAssessment.step_no == step_no,
        )
    )
    if existing is not None:
        return existing
    assessment = DecisionAssessment(
        id=uuid4(),
        tenant_id=tenant_id,
        incident_id=incident_id,
        step_no=step_no,
        feature_version=CAUSAL_FEATURE_VERSION,
        threshold_version=CAUSAL_THRESHOLD_VERSION,
        evidence_digest=digest,
        risk_score=100,
        reason=reason,
        outcome="ABSTAINED",
    )
    session.add(assessment)
    return assessment


async def inspect_operational_incident(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    incident_id: UUID,
    *,
    strategy: Literal["CAUSAL_OPERATIONAL", "ADAPTIVE", "FIXED_RUNBOOK"] = "CAUSAL_OPERATIONAL",
    allow_memory: bool = True,
) -> str:
    """Governed read-only operational investigation through probe gateway + causal engine.

    Always returns `"ABSTAINED"` so `IncidentWorkflow` moves the incident to `NEEDS_REVIEW`
    with persisted hypotheses, evidence, context manifest, and read-only recommendations.
    Never creates an `IncidentPlan` for external execution or calls any effect adapter.
    """
    started = time.perf_counter()
    max_probes = get_settings().max_probe_calls_per_incident
    if strategy == "FIXED_RUNBOOK":
        allow_memory = False

    async with sessions() as session:
        incident = await session.scalar(
            select(Incident).where(Incident.id == incident_id, Incident.tenant_id == tenant_id)
        )
        if incident is None:
            return "ABSTAINED"
        target_id = incident.target_id
        lesson_ids: list[str] = []
        lesson_rules: list[str] = []
        memory_mode = "NO_MEMORY_CONTROL"
        if allow_memory:
            from backend.memory.lessons import retrieve_active_lessons

            active_lessons = await retrieve_active_lessons(session, tenant_id, target_id, limit=4)
            lesson_ids = [str(item.id) for item in active_lessons]
            lesson_rules = [item.rule_id for item in active_lessons]
            memory_mode = "VALIDATED_LESSONS" if lesson_ids else "NO_MEMORY"

    target_cfg = get_operational_target(tenant_id, target_id)
    if target_cfg is None:
        async with sessions() as session:
            async with session.begin():
                await _record_operational_assessment(
                    session, tenant_id, incident_id, 1, [], "TOOL_UNAVAILABLE",
                )
        return "ABSTAINED"

    # Build probe plan under durable budget.
    collected_evidence_ids: list[str] = []
    last_probe_id = "ops.health"
    step_no = 0
    probe_denied = False

    # Step 1: Always probe ops.health first through governed operational gateway.
    try:
        step_no = 1
        health_res = await invoke_operational_probe(
            sessions, tenant_id, incident_id, 1, "ops.health", target_cfg,
        )
    except ProbeDenied:
        probe_denied = True
        health_res = None

    if health_res is not None and health_res.evidence_id is not None:
        collected_evidence_ids.append(str(health_res.evidence_id))
    if health_res is not None and health_res.outcome == "DENIED":
        probe_denied = True

    # Evaluate interim health observation from persisted DB rows to decide adaptive early stop.
    async def _evaluate_persisted() -> tuple[InvestigationReport, list[str]]:
        now_utc = datetime.now(UTC)
        async with sessions() as session:
            ev_rows = list(
                (await session.scalars(
                    select(Evidence).where(
                        Evidence.tenant_id == tenant_id,
                        Evidence.incident_id == incident_id,
                        Evidence.source_version == OPS_SOURCE_VERSION,
                    ).order_by(Evidence.captured_at, Evidence.id)
                )).all()
            )
        recs, corrupted = _evidence_rows_to_records(ev_rows, now=now_utc)
        rep = analyze_operational_evidence(recs, now=now_utc, onset_time=now_utc)
        return rep, corrupted

    if not probe_denied and health_res is not None and health_res.outcome == "OK":
        interim_report, _ = await _evaluate_persisted()
        healthy_early_stop = (
            strategy != "FIXED_RUNBOOK"
            and interim_report.decision == "NO_FAULT_CONFIRMED"
            and interim_report.evidence_summary["stale"] == 0
        )
        stale_early_stop = (
            strategy != "FIXED_RUNBOOK"
            and "ALL_EVIDENCE_STALE" in interim_report.abstention_reasons
        )

        if not healthy_early_stop and not stale_early_stop:
            if strategy == "FIXED_RUNBOOK":
                next_probes = [p for p in FIXED_OPS_PROBE_ORDER if p != "ops.health"]
            else:
                next_probes = _select_adaptive_queue(health_res.excerpt, target_cfg, lesson_rules)

            for probe_id in next_probes:
                if step_no >= max_probes:
                    break
                next_step = step_no + 1
                try:
                    res = await invoke_operational_probe(
                        sessions, tenant_id, incident_id, next_step, probe_id, target_cfg,
                    )
                except ProbeDenied:
                    break
                step_no = next_step
                last_probe_id = probe_id
                if res.evidence_id is not None:
                    collected_evidence_ids.append(str(res.evidence_id))
                if res.outcome == "DENIED":
                    probe_denied = True
                    break
                if strategy != "FIXED_RUNBOOK":
                    cur_report, _ = await _evaluate_persisted()
                    deps_done = (
                        not target_cfg.dependencies
                        or any(p == "ops.dependencies" for p in (probe_id,))
                        or bool(cur_report.dependency_edges)
                    )
                    if (
                        cur_report.decision == "RECOMMEND_RECOVERY"
                        and deps_done
                        and all(rc["ordinal_score"] >= 4.5 for rc in cur_report.root_causes)
                        and step_no >= 2
                    ):
                        break

    final_report, corrupted = await _evaluate_persisted()
    elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
    hypotheses_json = _report_to_workbench_hypotheses(final_report)

    if corrupted:
        assessment_reason = "HASH_MISMATCH"
        step_decision = "ABSTAINED_CORRUPTED"
    elif probe_denied:
        assessment_reason = "TOOL_BLOCKED"
        step_decision = "ABSTAINED_TOOL_BLOCKED"
    elif "ALL_EVIDENCE_STALE" in final_report.abstention_reasons or "STALE_PRIMARY_TELEMETRY" in final_report.abstention_reasons:
        assessment_reason = "STALE_EVIDENCE"
        step_decision = "ABSTAINED_STALE"
    elif final_report.decision == "NO_FAULT_CONFIRMED":
        assessment_reason = "TARGET_ALREADY_HEALTHY"
        step_decision = "ABSTAINED_NO_FAILURE"
    elif final_report.decision == "RECOMMEND_RECOVERY":
        assessment_reason = "READ_ONLY_RECOMMENDATION"
        step_decision = "CAUSAL_RECOMMENDATION_READY"
    else:
        assessment_reason = "INSUFFICIENT_EVIDENCE"
        step_decision = "ABSTAINED_INSUFFICIENT_EVIDENCE"

    cause_scores = {
        rc["fault_class"]: int(min(100, round(rc["ordinal_score"] * 10)))
        for rc in final_report.root_causes
    }
    final_step_no = max(1, step_no)

    async with sessions() as session:
        async with session.begin():
            assessment = await _record_operational_assessment(
                session, tenant_id, incident_id, final_step_no, collected_evidence_ids, assessment_reason,
            )
            await _write_step_tx(
                session,
                incident_id,
                final_step_no,
                collected_evidence_ids,
                step_decision,
                cause_scores,
                last_probe_id,
                model_id=CAUSAL_MODEL_ID,
                prompt_version="causal-v1",
                tenant_id=tenant_id,
                competing_hypotheses=hypotheses_json,
                elapsed_ms=elapsed_ms,
                lesson_ids=lesson_ids,
                memory_mode=memory_mode,
                incident_verified=assessment is not None,
            )

    # Always hand off to human review (`NEEDS_REVIEW`); external execution remains disabled.
    return "ABSTAINED"
