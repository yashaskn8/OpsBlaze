
"""E4 typed operational lessons: source-backed, revocable, never instructions.

Only independently witnessed RepoLens lessons can be activated in development.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.adapters.simulator import utc
from backend.events import notify_ui_event
from backend.lineage_projection import replace_record_edges
from backend.models import (
    ExperienceCapsule,
    ExperienceConsent,
    Incident,
    OperationalLesson,
    OutcomeRevision,
    TenantExperienceConsent,
    UIEvent,
)
from backend.monitoring_store import REPOLENS_MONITORING_WITNESS, repolens_witness_pair
from backend.settings import get_settings

LESSON_RULES = {
    "PROBE_HEALTH_FIRST": "Observe simulator target health before proposing any action.",
    "CHECK_VERSION": "Require a matching target version before the proposed simulator change.",
    "ESCALATE_UNCERTAIN": "Use operator review when the effect result is unknown or disputed.",
}


class LessonConflict(Exception):
    pass


def _lesson_text(rule_id, target_family):
    if target_family == "repolens":
        return "Observe RepoLens health before proposing any action." if rule_id == "PROBE_HEALTH_FIRST" else None
    return LESSON_RULES.get(rule_id)


async def _repolens_source_current(session, tenant_id, target_id, outcome):
    if outcome is None or outcome.witness_source != REPOLENS_MONITORING_WITNESS:
        return False
    observations = outcome.source_observations
    if (not isinstance(observations, list) or len(observations) != 2
            or not all(isinstance(item, dict) and item.get("source_id") == target_id for item in observations)):
        return False
    before, after = observations
    return await repolens_witness_pair(
        session, tenant_id, target_id, before.get("snapshot_sha256"), after.get("snapshot_sha256"),
    ) is not None


async def valid_source(
    session: AsyncSession, tenant_id: str, capsule_id: UUID,
) -> ExperienceCapsule | None:
    latest_outcome_id = (
        select(OutcomeRevision.id)
        .where(OutcomeRevision.tenant_id == tenant_id, OutcomeRevision.incident_id == ExperienceCapsule.incident_id)
        .order_by(OutcomeRevision.revision.desc()).limit(1)
        .correlate(ExperienceCapsule).scalar_subquery()
    )
    source = (await session.execute(
        select(ExperienceCapsule, Incident.target_id)
        .join(Incident, and_(Incident.id == ExperienceCapsule.incident_id, Incident.tenant_id == tenant_id))
        .join(ExperienceConsent, and_(
            ExperienceConsent.incident_id == Incident.id, ExperienceConsent.tenant_id == tenant_id,
            ExperienceConsent.allowed.is_(True), ExperienceConsent.epoch == ExperienceCapsule.consent_epoch,
        ))
        .outerjoin(TenantExperienceConsent, TenantExperienceConsent.tenant_id == ExperienceCapsule.tenant_id)
        .join(OutcomeRevision, and_(
            OutcomeRevision.id == latest_outcome_id,
            OutcomeRevision.id == ExperienceCapsule.outcome_revision_id,
            OutcomeRevision.label == "VERIFIED",
        ))
        .where(
            ExperienceCapsule.id == capsule_id,
            ExperienceCapsule.tenant_id == tenant_id,
            ExperienceCapsule.status == "VALID",
            ExperienceCapsule.expires_at > datetime.now(UTC),
            or_(
                and_(TenantExperienceConsent.tenant_id.is_(None), ExperienceCapsule.tenant_consent_epoch == 0),
                and_(TenantExperienceConsent.allowed.is_(True),
                     TenantExperienceConsent.epoch == ExperienceCapsule.tenant_consent_epoch),
            ),
        )
        .execution_options(populate_existing=True)
    )).one_or_none()
    if source is None:
        return None
    capsule, target_id = source
    if capsule.target_digest != hashlib.sha256(f"{tenant_id}:{target_id}".encode()).hexdigest():
        # The capsule's untrusted stored target tag must never authorize
        # a lesson for a different incident target.
        return None
    from backend.experiences import capsule_evidence_intact

    if not await capsule_evidence_intact(session, capsule, target_id):
        return None
    return capsule


async def create_draft(
    session: AsyncSession, tenant_id: str, capsule_id: UUID,
    rule_id: str,
) -> OperationalLesson:
    if rule_id not in LESSON_RULES:
        raise LessonConflict("lesson rule is not allowlisted")
    async with session.begin():
        source_incident = await session.scalar(
            select(ExperienceCapsule.incident_id).where(
                ExperienceCapsule.id == capsule_id,
                ExperienceCapsule.tenant_id == tenant_id,
            )
        )
        if source_incident is None:
            raise LessonConflict("source consent or outcome is not valid")
        # Serialize with E1 consent revocation and E2 adjudication, which
        # both lock the incident before invalidating derived artifacts.
        target_id = await session.scalar(
            select(Incident.target_id).where(
                Incident.id == source_incident, Incident.tenant_id == tenant_id,
            ).with_for_update()
        )
        if target_id is None:
            raise LessonConflict("source incident missing")
        capsule = await valid_source(session, tenant_id, capsule_id)
        if capsule is None:
            raise LessonConflict("source consent or outcome is not valid")
        outcome = await session.get(OutcomeRevision, capsule.outcome_revision_id)
        family = "simulator"
        if outcome.witness_source == REPOLENS_MONITORING_WITNESS:
            if not await _repolens_source_current(session, tenant_id, target_id, outcome):
                raise LessonConflict("RepoLens monitoring source no longer eligible")
            family = "repolens"
        summary = _lesson_text(rule_id, family)
        if summary is None:
            raise LessonConflict("rule is not allowed for the outcome family")
        existing = await session.scalar(
            select(OperationalLesson).where(
                OperationalLesson.tenant_id == tenant_id,
                OperationalLesson.source_capsule_id == capsule_id,
                OperationalLesson.rule_id == rule_id,
            )
        )
        if existing is not None:
            return existing
        lesson = OperationalLesson(
            id=uuid5(NAMESPACE_URL, f"opsblaze/lesson/{tenant_id}/{capsule_id}/{rule_id}"),
            tenant_id=tenant_id, source_capsule_id=capsule_id,
            source_outcome_id=capsule.outcome_revision_id,
            target_digest=capsule.target_digest, rule_id=rule_id,
            summary_redacted=summary, target_family=family,
            consent_epoch=capsule.consent_epoch, status="DRAFT",
            version=1, valid_from=datetime.now(UTC),
            valid_until=min(
                utc(capsule.expires_at),
                datetime.now(UTC) + timedelta(days=7),
            ),
        )
        session.add(lesson)
        await session.flush()
        await replace_record_edges(session, tenant_id, source_incident, "lesson", lesson)
    return lesson


async def validate_draft(
    session: AsyncSession, tenant_id: str, lesson_id: UUID,
    expected_version: int,
) -> OperationalLesson | None:
    return await _review_lesson(session, tenant_id, lesson_id, expected_version, reviewer_id=None)


async def activate_repolens_lesson(
    session: AsyncSession, tenant_id: str, lesson_id: UUID,
    expected_version: int, *, reviewer_id: str,
) -> OperationalLesson | None:
    if get_settings().environment != "development" or not reviewer_id:
        raise LessonConflict("lesson activation requires an independent development reviewer")
    return await _review_lesson(session, tenant_id, lesson_id, expected_version, reviewer_id=reviewer_id)


async def _review_lesson(session, tenant_id, lesson_id, expected_version, *, reviewer_id):
    activating = reviewer_id is not None
    async with session.begin():
        # Read the source first but never lock the lesson ahead of Incident:
        # E1/E2 would otherwise lock Incident then wait for Lesson, deadlocking.
        source_incident = await session.scalar(
            select(ExperienceCapsule.incident_id)
            .join(
                OperationalLesson,
                OperationalLesson.source_capsule_id == ExperienceCapsule.id,
            )
            .where(
                OperationalLesson.id == lesson_id,
                OperationalLesson.tenant_id == tenant_id,
                ExperienceCapsule.tenant_id == tenant_id,
            )
        )
        if source_incident is None:
            return None
        incident = await session.scalar(
            select(Incident).where(
                Incident.id == source_incident, Incident.tenant_id == tenant_id,
            ).with_for_update()
        )
        if incident is None:
            raise LessonConflict("source incident missing")
        lesson = await session.scalar(
            select(OperationalLesson).where(
                OperationalLesson.id == lesson_id,
                OperationalLesson.tenant_id == tenant_id,
            ).with_for_update().execution_options(populate_existing=True)
        )
        if lesson is None:
            return None
        expected_status = "VALIDATED" if activating else "DRAFT"
        if lesson.version != expected_version or lesson.status != expected_status:
            raise LessonConflict("stale lesson version or state")
        source = await valid_source(session, tenant_id, lesson.source_capsule_id)
        if (
            source is None or source.consent_epoch != lesson.consent_epoch
            or source.target_digest != lesson.target_digest
            or source.outcome_revision_id != lesson.source_outcome_id
        ):
            raise LessonConflict("source lineage changed")
        now = datetime.now(UTC)
        if (
            not utc(lesson.valid_from) <= now < utc(lesson.valid_until)
            or utc(lesson.valid_until) > utc(source.expires_at)
        ):
            raise LessonConflict("lesson validity window is not source-bounded")
        if (
            lesson.rule_id not in LESSON_RULES
            or lesson.summary_redacted != _lesson_text(lesson.rule_id, lesson.target_family)
        ):
            raise LessonConflict("lesson text or rule was changed")
        if activating:
            outcome = await session.get(OutcomeRevision, lesson.source_outcome_id)
            if (lesson.target_family != "repolens" or reviewer_id == incident.created_by
                    or not await _repolens_source_current(session, tenant_id, incident.target_id, outcome)):
                raise LessonConflict("independent approval and a current RepoLens witness are required")
            session.add(UIEvent(tenant_id=tenant_id, incident_id=incident.id, kind="LESSON_ACTIVATED",
                                projection_version=incident.status_version))
            await notify_ui_event(session, tenant_id, incident.id)
        lesson.status = "ACTIVE" if activating else "VALIDATED"
        lesson.version += 1
    return lesson


async def revoke_lesson(
    session: AsyncSession, tenant_id: str, lesson_id: UUID,
    expected_version: int,
    *,
    conflict_evidence: dict | None = None,
) -> OperationalLesson | None:
    async with session.begin():
        lesson = await session.scalar(
            select(OperationalLesson).where(
                OperationalLesson.id == lesson_id,
                OperationalLesson.tenant_id == tenant_id,
            ).with_for_update()
        )
        if lesson is None:
            return None
        if lesson.version != expected_version:
            raise LessonConflict("stale lesson version")
        if lesson.status == "REVOKED":
            raise LessonConflict("already revoked")
        lesson.status = "REVOKED"
        lesson.version += 1
        if isinstance(conflict_evidence, dict):
            lesson.conflict_evidence = dict(conflict_evidence)
    return lesson


async def retrieve_active_lessons(
    session: AsyncSession, tenant_id: str, target_id: str, limit: int = 4,
    *, target_family: str = "simulator", policy_id: str = "deterministic-v1",
) -> list[OperationalLesson]:
    """Fail closed on expiry, consent loss, target family/policy mismatch, or corrected outcome."""
    if limit < 1 or limit > 8:
        raise ValueError("lesson result limit must be 1–8")
    if target_family == "repolens" and get_settings().environment != "development":
        return []
    now = datetime.now(UTC)
    digest = hashlib.sha256(f"{tenant_id}:{target_id}".encode()).hexdigest()
    latest_outcome_id = (
        select(OutcomeRevision.id)
        .where(
            OutcomeRevision.tenant_id == tenant_id,
            OutcomeRevision.incident_id == ExperienceCapsule.incident_id,
        )
        .order_by(OutcomeRevision.revision.desc())
        .limit(1)
        .correlate(ExperienceCapsule)
        .scalar_subquery()
    )
    rows = (await session.execute(
        select(OperationalLesson, ExperienceCapsule, Incident.target_id, OutcomeRevision)
        .join(
            ExperienceCapsule,
            and_(
                ExperienceCapsule.id == OperationalLesson.source_capsule_id,
                ExperienceCapsule.tenant_id == tenant_id,
            ),
        )
        .join(
            Incident,
            and_(
                Incident.id == ExperienceCapsule.incident_id,
                Incident.tenant_id == tenant_id,
            ),
        )
        .join(
            ExperienceConsent,
            and_(
                ExperienceConsent.incident_id == Incident.id,
                ExperienceConsent.tenant_id == tenant_id,
                ExperienceConsent.allowed.is_(True),
                ExperienceConsent.epoch == ExperienceCapsule.consent_epoch,
            ),
        )
        .outerjoin(
            TenantExperienceConsent,
            TenantExperienceConsent.tenant_id == ExperienceCapsule.tenant_id,
        )
        .join(
            OutcomeRevision,
            and_(
                OutcomeRevision.id == latest_outcome_id,
                OutcomeRevision.id == ExperienceCapsule.outcome_revision_id,
                OutcomeRevision.label == "VERIFIED",
            ),
        )
        .where(
            OperationalLesson.tenant_id == tenant_id,
            OperationalLesson.target_digest == digest,
            OperationalLesson.status == "ACTIVE",
            OperationalLesson.target_family == target_family,
            OperationalLesson.policy_id == policy_id,
            OperationalLesson.valid_until > now,
            OperationalLesson.consent_epoch == ExperienceCapsule.consent_epoch,
            OperationalLesson.source_outcome_id == ExperienceCapsule.outcome_revision_id,
            OperationalLesson.target_digest == ExperienceCapsule.target_digest,
            ExperienceCapsule.status == "VALID",
            ExperienceCapsule.expires_at > now,
            or_(
                and_(
                    TenantExperienceConsent.tenant_id.is_(None),
                    ExperienceCapsule.tenant_consent_epoch == 0,
                ),
                and_(
                    TenantExperienceConsent.allowed.is_(True),
                    TenantExperienceConsent.epoch == ExperienceCapsule.tenant_consent_epoch,
                ),
            ),
        )
        .order_by(OperationalLesson.created_at.desc())
        .limit(limit * 4)
        .execution_options(populate_existing=True)
    )).all()
    if not rows:
        return []
    from backend.experiences import capsule_evidence_intact

    allowed: list[OperationalLesson] = []
    for lesson, capsule, resolved_target_id, outcome in rows:
        if (
            capsule.target_digest
            != hashlib.sha256(f"{tenant_id}:{resolved_target_id}".encode()).hexdigest()
        ):
            continue
        if (
            lesson.summary_redacted != _lesson_text(lesson.rule_id, lesson.target_family)
            or not utc(lesson.valid_from) <= now < utc(lesson.valid_until)
            or utc(lesson.valid_until) > utc(capsule.expires_at)
        ):
            continue
        if not await capsule_evidence_intact(session, capsule, resolved_target_id):
            continue
        if (outcome.witness_source == REPOLENS_MONITORING_WITNESS) != (target_family == "repolens"):
            continue
        if target_family == "repolens" and not await _repolens_source_current(session, tenant_id, resolved_target_id, outcome):
            continue
        allowed.append(lesson)
        if len(allowed) >= limit:
            break
    return allowed


def rank_applicable_lessons(
    lessons: list[OperationalLesson],
    *,
    preferred_rules: tuple[str, ...] = (),
) -> list[OperationalLesson]:
    """Deduplicate by rule_id and deterministically prioritize preferred applicable rules."""
    priority = {rule: idx for idx, rule in enumerate(preferred_rules)}
    best_by_rule: dict[str, OperationalLesson] = {}
    for lesson in lessons:
        prev = best_by_rule.get(lesson.rule_id)
        if prev is None or (
            utc(lesson.valid_until),
            lesson.version,
        ) > (
            utc(prev.valid_until),
            prev.version,
        ):
            best_by_rule[lesson.rule_id] = lesson
    return sorted(
        best_by_rule.values(),
        key=lambda item: (
            priority.get(item.rule_id, len(priority)),
            -item.version,
            str(item.id),
        ),
    )


async def evaluate_memory_vs_no_memory(
    session: AsyncSession, tenant_id: str, target_id: str,
    *, iterations: int = 5,
) -> dict:
    """E4-07: lab latency and context comparison against isolated no-memory control."""
    from math import ceil
    from statistics import median
    from time import perf_counter

    if not 1 <= iterations <= 20:
        raise ValueError("iterations must be 1–20")
    with_mem_ms: list[float] = []
    no_mem_ms: list[float] = []
    mem_items: list[dict] = []
    mem_mode = "NO_MEMORY"
    for _ in range(iterations):
        t0 = perf_counter()
        mem_items, mem_mode = await retrieve_cited_memory_context(
            session, tenant_id, target_id, allow_memory=True,
        )
        with_mem_ms.append((perf_counter() - t0) * 1000.0)
        t1 = perf_counter()
        _, ctrl_mode = await retrieve_cited_memory_context(
            session, tenant_id, target_id, allow_memory=False,
        )
        no_mem_ms.append((perf_counter() - t1) * 1000.0)
    with_mem_ms.sort()
    no_mem_ms.sort()
    p95_idx = ceil(0.95 * iterations) - 1
    return {
        "scope": "SIMULATOR_LAB_ONLY",
        "iterations": iterations,
        "memory_mode": mem_mode,
        "control_mode": ctrl_mode,
        "cited_lesson_count": len(mem_items),
        "with_memory_p50_ms": round(median(with_mem_ms), 3),
        "with_memory_p95_ms": round(with_mem_ms[p95_idx], 3),
        "no_memory_p50_ms": round(median(no_mem_ms), 3),
        "no_memory_p95_ms": round(no_mem_ms[p95_idx], 3),
        "latency_overhead_p95_ms": round(max(0.0, with_mem_ms[p95_idx] - no_mem_ms[p95_idx]), 3),
        "measured_ai_comparison": False,
        "promotion_eligible": False,
    }


async def retrieve_cited_memory_context(
    session: AsyncSession,
    tenant_id: str,
    target_id: str,
    *,
    limit: int = 4,
    allow_memory: bool = True,
    target_family: str = "simulator",
) -> tuple[list[dict], str]:
    """E4-04: bounded cited lower-trust lesson context with explicit no-memory fallback.

    Lessons are strictly lower-trust advisory context; they never authorize effects,
    override fresh probe evidence, or expand tool permissions.
    """
    if not allow_memory:
        return [], "NO_MEMORY_CONTROL"
    try:
        lessons = await retrieve_active_lessons(
            session, tenant_id, target_id, limit=limit, target_family=target_family,
        )
    except SQLAlchemyError:
        return [], "MEMORY_FALLBACK_UNAVAILABLE"
    if not lessons:
        return [], "NO_MEMORY"
    cited = [
        {
            "lesson_id": str(lesson.id),
            "rule_id": lesson.rule_id,
            "version": lesson.version,
            "summary_redacted": lesson.summary_redacted,
            "trust_level": "LOWER_TRUST_ADVISORY_ONLY",
            "source_capsule_id": str(lesson.source_capsule_id),
            "source_outcome_id": str(lesson.source_outcome_id),
        }
        for lesson in lessons
    ]
    return cited, "VALIDATED_LESSONS"
