"""P1 bounded operator view over authoritative incident records."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.adapters.simulator import utc
from backend.evidence_reporting import record_evidence_access
from backend.handoff import DEFAULT_HANDOFF_STEPS
from backend.investigator.historical_admission import project_historical_admission_receipt
from backend.investigator.runtime_causal import (
    CAUSAL_FEATURE_VERSION,
    CAUSAL_MODEL_ID,
    CAUSAL_THRESHOLD_VERSION,
    project_operational_dependency_impact,
)
from backend.lineage_refs import (
    MAX_EVIDENCE_REFS,
    bounded_evidence_refs,
    reference_uuid,
)
from backend.models import (
    DecisionAssessment,
    EffectReceipt,
    Evidence,
    HypothesisStep,
    ModelAdvisory,
)
from backend.outcomes import recorded_recovery_timing
from backend.probes.gateway import evidence_display
from backend.probes.operational_gateway import project_runtime_source_location
from backend.probes.operational_targets import get_operational_target
from backend.schemas import IncidentView
from backend.services import find_incident

STEP_LIMIT = 20
LAB_CAUSES = ("simulated_target_unhealthy", "no_simulated_fault")
OPERATIONAL_CAUSES = (
    "application_failure",
    "dependency_unavailable",
    "configuration_mismatch",
    "resource_pressure",
    "database_contention",
    "sqlite_schema",
    "postgres_schema",
    "service_process_stopped",
    "healthy_no_fault",
    "unknown_degradation",
)
HYPOTHESIS_CAUSES = (*LAB_CAUSES, "source_unavailable", "transient_or_version_drift", *OPERATIONAL_CAUSES)
HYPOTHESIS_STATUSES = ("SUPPORTED", "CANDIDATE", "REFUTED", "INSUFFICIENT_EVIDENCE")
HYPOTHESIS_ROLES = ("ROOT_CAUSE", "CONTRIBUTING_FACTOR", "SYMPTOM", "REFUTED", "INSUFFICIENT_EVIDENCE")
ADVISORY_FALLBACK_REASONS = {
    "FAILED": {"UNCONFIRMED", "PROVIDER_UNAVAILABLE", "PROVIDER_TIMEOUT", "INVALID_RESPONSE", "BUDGET_EXCEEDED"},
    "SKIPPED": {"BUDGET_DENIED", "DISABLED", "CONTEXT_UNAVAILABLE"},
}


def _complete_refs(values: object, allowed: set[UUID]) -> set[UUID] | None:
    candidates, truncated, valid = bounded_evidence_refs(values, MAX_EVIDENCE_REFS)
    parsed = {reference_uuid(item) for item in candidates}
    if truncated or not valid or None in parsed or not parsed <= allowed:
        return None
    return parsed


def _project_recommendations(values: object, scoped_ids: set[UUID]) -> list[dict]:
    if not isinstance(values, list):
        return []
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for value in values[:16]:
        if (not isinstance(value, dict) or "scope" in value
                or value.get("incident_cause_certificate") is False):
            # Observation-only evidence is not a recovery cause, even if a
            # stored row contains a recommendation-shaped payload.
            continue
        rec = value.get("recommendation")
        if not isinstance(rec, dict):
            continue
        fault_class = rec.get("fault_class")
        target_service = rec.get("target_service")
        objective = rec.get("action_objective")
        if (
            fault_class not in OPERATIONAL_CAUSES or fault_class == "healthy_no_fault"
            or not isinstance(target_service, str) or not 1 <= len(target_service) <= 128
            or not isinstance(objective, str) or not 1 <= len(objective) <= 512
        ):
            continue
        if (
            value.get("status") != "SUPPORTED" or value.get("role") != "ROOT_CAUSE"
            or value.get("cause") != fault_class or value.get("service") != target_service
            or rec.get("auto_execute") is not False
        ):
            continue
        support = _complete_refs(value.get("supporting_evidence_ids"), scoped_ids)
        counter = _complete_refs(value.get("counter_evidence_ids"), scoped_ids)
        cited = _complete_refs(rec.get("supporting_evidence_ids"), scoped_ids)
        if not support or counter is None or not cited or not cited <= support:
            continue
        scoped = list(dict.fromkeys(str(item) for item in rec["supporting_evidence_ids"]))
        key = (target_service, fault_class)
        if key in seen:
            continue
        seen.add(key)
        checks = rec.get("postcondition_checks")
        out.append({
            "target_service": target_service,
            "fault_class": fault_class,
            "action_objective": objective,
            "supporting_evidence_ids": scoped,
            "required_authorization": str(rec.get("required_authorization", "Human operator approval"))[:256],
            "rollback_plan": str(rec.get("rollback_plan", ""))[:512],
            "postcondition_checks": [str(c)[:256] for c in (checks if isinstance(checks, list) else [])[:8]],
            "auto_execute": False,
        })
    return out


def project_hypotheses(
    values: object, scoped_ids: set[UUID], *, usable_ids: set[UUID] | None = None,
) -> tuple[list[dict], bool]:
    if not isinstance(values, list):
        return [], False
    hypotheses = {}
    usable_ids = scoped_ids if usable_ids is None else usable_ids
    incomplete = len(values) > len(HYPOTHESIS_CAUSES)
    for value in values[:len(HYPOTHESIS_CAUSES)]:
        if not isinstance(value, dict):
            continue
        cause, status = value.get("cause"), value.get("status")
        # Historical rows labeled healthy evidence as a cause; keep their evidence, not that label.
        if cause == "healthy_no_fault" or cause not in HYPOTHESIS_CAUSES or status not in HYPOTHESIS_STATUSES:
            continue
        service = value.get("service")
        dedup_key = (cause, service if isinstance(service, str) and 1 <= len(service) <= 128 else None)
        if dedup_key in hypotheses:
            continue
        hypothesis: dict = {"cause": cause, "status": status}
        if isinstance(service, str) and 1 <= len(service) <= 128 and cause in OPERATIONAL_CAUSES:
            hypothesis["service"] = service
        role = value.get("role")
        if role in HYPOTHESIS_ROLES and cause in OPERATIONAL_CAUSES:
            hypothesis["role"] = role
        lacks_basis = False
        for field in ("supporting_evidence_ids", "counter_evidence_ids"):
            candidates, truncated, valid = bounded_evidence_refs(value.get(field), MAX_EVIDENCE_REFS)
            parsed = [reference_uuid(item) for item in candidates]
            hypothesis[field] = list(dict.fromkeys(str(item) for item in parsed if item in scoped_ids))
            lacks_basis |= truncated or not valid or any(item not in usable_ids for item in parsed)
        required = "supporting_evidence_ids" if status == "SUPPORTED" else "counter_evidence_ids"
        if status in ("SUPPORTED", "REFUTED") and not hypothesis[required] and cause != "source_unavailable":
            lacks_basis = True
        if lacks_basis and status in ("SUPPORTED", "REFUTED"):
            hypothesis["status"] = "INSUFFICIENT_EVIDENCE"
            if "role" in hypothesis:
                hypothesis["role"] = "INSUFFICIENT_EVIDENCE"
        if "scope" in value or value.get("incident_cause_certificate") is False:
            # Preserve the precisely bounded operation observation without
            # letting a scoped claim render or project as a whole-incident root.
            scope = value.get("scope")
            observed_scope = (
                (cause == "application_failure" and scope == "observed_operation_given_realized_inputs")
                or (cause == "configuration_mismatch" and scope == "observed_local_loaded_revision_mismatch")
                or (cause == "database_contention" and scope in (
                    "observed_local_database_concurrency_failure", "observed_local_postgresql_concurrency_failure",
                ))
                or (cause == "resource_pressure" and scope in (
                    "observed_local_database_capacity_failure", "observed_local_queue_admission_failure",
                ))
            )
            if observed_scope and value.get("incident_cause_certificate") is False:
                hypothesis["scope"] = scope
                hypothesis["incident_cause_certificate"] = False
                if hypothesis["status"] == "SUPPORTED" and not lacks_basis:
                    hypothesis["role"] = "SYMPTOM"
                else:
                    hypothesis["status"] = hypothesis["role"] = "INSUFFICIENT_EVIDENCE"
            else:
                hypothesis["status"] = hypothesis["role"] = "INSUFFICIENT_EVIDENCE"
                lacks_basis = True
        incomplete |= lacks_basis
        hypotheses[dedup_key] = hypothesis
    return list(hypotheses.values()), incomplete


async def read_investigation(
    session: AsyncSession, tenant_id: str, incident_id: UUID, probe_limit: int,
    *, audit_actor: str | None = None,
) -> dict | None:
    if session.bind.dialect.name == "postgresql":
        # All bounded reads in one operator response see the same durable snapshot.
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    incident = await find_incident(session, tenant_id, incident_id)
    if incident is None:
        return None
    rows = (await session.scalars(select(HypothesisStep).where(
        HypothesisStep.incident_id == incident.id,
    ).order_by(HypothesisStep.step_no.desc()).limit(STEP_LIMIT + 1))).all()
    steps = []
    visible_rows = rows[:STEP_LIMIT]
    remaining = MAX_EVIDENCE_REFS
    evidence_ids = set()
    for row in visible_rows:
        candidates, truncated, valid = bounded_evidence_refs(row.evidence_ids, remaining)
        remaining -= len(candidates)
        parsed = [reference_uuid(item) for item in candidates]
        refs = list(dict.fromkeys(item for item in parsed if item is not None))
        evidence_ids.update(refs)
        scores = row.cause_scores if isinstance(row.cause_scores, dict) else {}
        steps.append({
            "step_no": row.step_no, "decision": row.decision, "probe_id": row.probe_id,
            "recorded_at": utc(row.created_at).astimezone(UTC).isoformat(),
            "historical_evidence_admission": project_historical_admission_receipt(row.historical_evidence_admission),
            "hypotheses": [name for name in LAB_CAUSES if name in scores],
            "evidence_ids": refs, "incomplete_evidence": truncated or not valid or None in parsed,
        })
    # Spend the evidence-reference budget on recent decisions first, but
    # return the chronology in its original ascending order.
    visible_rows.reverse()
    steps.reverse()
    evidence = {}
    evidence_rows = []
    if evidence_ids:
        evidence_rows = (await session.scalars(select(Evidence).where(
            Evidence.incident_id == incident.id, Evidence.tenant_id == tenant_id,
            Evidence.target_id == incident.target_id, Evidence.id.in_(evidence_ids),
        ))).all()
        for row in evidence_rows:
            item = {
                "id": str(row.id), "source": row.source, "validity": row.validity,
                "observed_at": utc(row.observed_at).astimezone(UTC).isoformat(),
                "captured_at": utc(row.captured_at).astimezone(UTC).isoformat(),
                "expires_at": utc(row.expires_at).astimezone(UTC).isoformat() if row.expires_at else None,
                **evidence_display(row),
            }
            if item["freshness"] != "EXPIRED" and hashlib.sha256(
                row.redacted_excerpt.encode("utf-8")
            ).hexdigest() != row.sha256:
                item.update(validity="INVALID", freshness="UNAVAILABLE", redacted_excerpt="[UNVERIFIED_REDACTED]")
            source_location = project_runtime_source_location(row) if item["freshness"] != "UNAVAILABLE" else None
            if source_location is not None:
                item["source_location"] = source_location
            evidence[row.id] = item
    usable_ids = {
        row.id for row in evidence_rows if evidence[row.id]["freshness"] in ("FRESH", "STALE")
    }
    fresh_ids = {row.id for row in evidence_rows if evidence[row.id]["freshness"] == "FRESH"}
    assessment = (await session.execute(select(
        DecisionAssessment.reason, DecisionAssessment.outcome, DecisionAssessment.step_no,
        DecisionAssessment.evidence_digest, DecisionAssessment.feature_version,
        DecisionAssessment.threshold_version, DecisionAssessment.risk_score,
    ).where(DecisionAssessment.incident_id == incident.id, DecisionAssessment.tenant_id == tenant_id)
        .order_by(DecisionAssessment.step_no.desc()).limit(1))).one_or_none()
    recorded_recommendation = assessment is not None and assessment.reason == "READ_ONLY_RECOMMENDATION"
    allow_recommendations = (
        recorded_recommendation and assessment.outcome == "ABSTAINED"
        and assessment.feature_version == CAUSAL_FEATURE_VERSION
        and assessment.threshold_version == CAUSAL_THRESHOLD_VERSION
        and assessment.risk_score == 100
    )
    recommendations: list[dict] = []
    dependency_impact: list[dict] = []
    stored_by_id = {row.id: row for row in evidence_rows}
    for row, step in zip(visible_rows, steps, strict=True):
        refs = step.pop("evidence_ids")
        scoped = {item: evidence[item] for item in refs if item in evidence}
        step["evidence"] = list(scoped.values())
        step["competing_hypotheses"], incomplete = project_hypotheses(
            row.competing_hypotheses, set(scoped), usable_ids=set(scoped) & usable_ids,
        )
        step["incomplete_evidence"] |= incomplete or len(scoped) != len(refs)
        if (
            allow_recommendations and row is visible_rows[-1]
            and row.step_no == assessment.step_no
            and row.model_id == CAUSAL_MODEL_ID and row.decision == "CAUSAL_RECOMMENDATION_READY"
            and not step["incomplete_evidence"]
            and _complete_refs(row.evidence_ids, set(scoped))
            and hashlib.sha256(json.dumps(row.evidence_ids, separators=(",", ":")).encode("utf-8")).hexdigest()
                == assessment.evidence_digest
        ):
            recommendations = _project_recommendations(row.competing_hypotheses, set(scoped) & fresh_ids)
            if recommendations:
                target = get_operational_target(tenant_id, incident.target_id)
                if target is not None:
                    dependency_impact = project_operational_dependency_impact(
                        [stored_by_id[ref] for ref in scoped if ref in fresh_ids],
                        target, {rec["target_service"] for rec in recommendations}, now=datetime.now(UTC),
                    )
    advisory = (await session.execute(select(ModelAdvisory.state, ModelAdvisory.reason_code).where(
        ModelAdvisory.incident_id == incident.id, ModelAdvisory.tenant_id == tenant_id,
        ModelAdvisory.state.in_(ADVISORY_FALLBACK_REASONS),
    ))).one_or_none()
    fallback = None
    if advisory is not None:
        fallback = advisory.reason_code if advisory.reason_code in ADVISORY_FALLBACK_REASONS[advisory.state] else "UNKNOWN"
    latest_effect = await session.scalar(select(EffectReceipt.state).where(
        EffectReceipt.incident_id == incident.id, EffectReceipt.tenant_id == tenant_id,
    ).order_by(EffectReceipt.created_at.desc(), EffectReceipt.id.desc()).limit(1))
    recovery = await recorded_recovery_timing(session, tenant_id, incident.id, include_outcome_source=True)
    handoff_reason = incident.operator_handoff_reason
    handoff = None
    if incident.status_projection == "NEEDS_REVIEW" and handoff_reason in DEFAULT_HANDOFF_STEPS:
        handoff = {"reason_code": handoff_reason, "next_steps": DEFAULT_HANDOFF_STEPS[handoff_reason]}
    report = {
        "incident": IncidentView.model_validate(incident),
        "probe_budget": {"used": incident.probe_used, "limit": probe_limit,
                         "remaining": max(0, probe_limit - incident.probe_used)},
        "steps": steps,
        "steps_truncated": len(rows) > STEP_LIMIT,
        # Counts refer only to distinct persisted rows cited in this bounded view.
        # Decision-time analytical inputs may fan out from (or omit) these rows.
        "evidence_view": {
            "scope": "DISPLAYED_CITED_ROWS_ONLY",
            "unique_records": len(evidence),
            "freshness_basis": "AT_READ_TIME",
            "historical_admission_counts": None,
        },
        "latest_assessment": {name: getattr(assessment, name) for name in ("reason", "outcome", "step_no")} if assessment else None,
        "recommendations_withheld": bool(recorded_recommendation and not recommendations),
        "operator_handoff": handoff,
        "advisory_fallback_reason": fallback,
        "latest_effect_state": latest_effect,
        "recovery": recovery,
        "recommendations": recommendations,
        "dependency_impact": dependency_impact,
    }
    if audit_actor is not None and evidence_rows:
        accessed = [(row.id, row.classification) for row in evidence_rows]
        # End the read-only projection snapshot before persisting the access event.
        await session.rollback()
        await record_evidence_access(session, tenant_id, incident_id, audit_actor, "INVESTIGATION", accessed)
    return report
