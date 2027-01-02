from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Incident(Base):
    __tablename__ = "incident"
    __table_args__ = (
        UniqueConstraint("tenant_id", "client_key", name="uq_incident_tenant_client_key"),
        Index("ix_incident_tenant_created", "tenant_id", "created_at", "id"),
        Index(
            "ix_incident_tenant_target_status",
            "tenant_id",
            "target_id",
            "status_projection",
        ),
        Index(
            "ix_incident_active_tenant",
            "tenant_id",
            postgresql_where=text(
                "status_projection IN ('DISPATCH_PENDING', 'INVESTIGATING', 'AWAITING_APPROVAL', "
                "'PLAN_DECIDED', 'EXECUTING', 'CANCEL_REQUESTED', 'REVIEW_ACKNOWLEDGED')"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    client_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(256), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(48))
    status_projection: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="DISPATCH_PENDING"
    )
    status_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="1"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    probe_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    projector_lock_marker: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    phase_entered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    operator_handoff_reason: Mapped[str | None] = mapped_column(String(32))


class A2ATask(Base):
    """Durable peer-owned A2A admission tied to the existing incident outbox."""
    __tablename__ = "a2a_task"
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner", "message_id", name="uq_a2a_message"),
        Index("ix_a2a_owner_created", "tenant_id", "owner", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner: Mapped[str] = mapped_column(String(64), nullable=False)
    message_id: Mapped[str] = mapped_column(String(128), nullable=False)
    skill: Mapped[str] = mapped_column(String(32), nullable=False)
    resource: Mapped[str] = mapped_column(String(256), nullable=False)
    binding: Mapped[str | None] = mapped_column(String(64))
    incident_id: Mapped[UUID | None] = mapped_column(ForeignKey("incident.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IncidentCoordination(Base):
    """Operator metadata revisions; never part of recovery authorization."""
    __tablename__ = "incident_coordination"
    __table_args__ = (
        CheckConstraint("revision >= 1 AND revision <= 1000", name="ck_coord_revision"),
        CheckConstraint("severity IS NULL OR severity IN ('SEV1','SEV2','SEV3','SEV4')", name="ck_coord_severity"),
        CheckConstraint("ack_target_minutes IS NULL OR ack_target_minutes BETWEEN 1 AND 43200", name="ck_coord_ack_target"),
        CheckConstraint("resolve_target_minutes IS NULL OR resolve_target_minutes BETWEEN 1 AND 43200", name="ck_coord_resolve_target"),
        CheckConstraint("ack_target_minutes IS NULL OR resolve_target_minutes IS NULL OR ack_target_minutes <= resolve_target_minutes", name="ck_coord_target_order"),
    )
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    severity: Mapped[str | None] = mapped_column(String(4))
    owner_team: Mapped[str | None] = mapped_column(String(64))
    ack_target_minutes: Mapped[int | None] = mapped_column(Integer)
    resolve_target_minutes: Mapped[int | None] = mapped_column(Integer)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    changed_by: Mapped[str] = mapped_column(String(48), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TraceRef(Base):
    """Local recorded-span reference; never an effect or recovery authority."""
    __tablename__ = "trace_ref"
    __table_args__ = (
        UniqueConstraint("record_type", "record_id", name="uq_trace_ref_record"),
        Index("ix_trace_ref_incident_trace", "tenant_id", "incident_id", "trace_id", "id"),
        CheckConstraint("record_type IN ('incident', 'outcome')", name="ck_trace_ref_kind"),
        CheckConstraint("length(trace_id) = 32 AND length(span_id) = 16", name="ck_trace_ref_length"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id", ondelete="CASCADE"), nullable=False,
    )
    record_type: Mapped[str] = mapped_column(String(16), nullable=False)
    record_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(32), nullable=False)
    span_id: Mapped[str] = mapped_column(String(16), nullable=False)


class LineageEdge(Base):
    """Rebuildable P3 evidence projection, never an approval authority."""
    __tablename__ = "lineage_edge"
    __table_args__ = (
        CheckConstraint(
            "(((to_type = 'evidence' AND ((from_type = 'hypothesis' AND relation = 'CITES') "
            "OR (from_type = 'plan' AND relation = 'JUSTIFIED_BY'))) "
            "OR (from_type = 'approval' AND to_type = 'plan' AND relation = 'REVIEWS') "
            "OR (from_type = 'outcome' AND to_type = 'effect' AND relation = 'WITNESSES')) "
            "OR (from_type = 'effect' AND ((to_type = 'plan' AND "
            "relation IN ('PREPARED_FOR', 'REFERENCES_PLAN', 'AUTHORIZED_BY')) "
            "OR (to_type = 'approval' AND relation = 'AUTHORIZED_BY_GRANT')))) "
            "OR (from_type = 'experience' AND to_type = 'outcome' AND relation = 'DERIVED_FROM') "
            "OR (from_type = 'lesson' AND to_type = 'experience' AND relation = 'SUPPORTED_BY') "
            "OR (from_type = 'failure' AND to_type = 'outcome' AND relation = 'CLASSIFIES')",
            name="ck_lineage_edge_learning_relation",
        ),
        Index("ix_lineage_edge_incident_created", "tenant_id", "incident_id", "created_at"),
        Index("ix_lineage_edge_source", "from_type", "from_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id", ondelete="CASCADE"), primary_key=True,
    )
    from_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    from_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    to_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    to_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    relation: Mapped[str] = mapped_column(String(24), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class LineageRecoveryCheckpoint(Base):
    """Owner-only cursor for the bounded P3 repair sweep."""

    __tablename__ = "lineage_recovery_checkpoint"
    __table_args__ = (CheckConstraint("id = 1", name="ck_lineage_recovery_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    phase: Mapped[str | None] = mapped_column(String(16))
    source_cursor: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    edge_cursor: Mapped[list[str] | None] = mapped_column(JSON)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OutboxEntry(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        Index(
            "ix_outbox_age_pending", "created_at",
            postgresql_where=text("delivered_at IS NULL"),
        ),
        Index(
            "ix_outbox_pending",
            "available_at",
            "id",
            postgresql_where=text(
                "delivered_at IS NULL AND dead_lettered_at IS NULL"
            ),
        ),
        Index(
            "ix_outbox_dead_letter", "dead_lettered_at", "id",
            postgresql_where=text("dead_lettered_at IS NOT NULL"),
        ),
        Index("uq_outbox_redrive_source", "redrive_source_id", unique=True),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_lettered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_letter_code: Mapped[str | None] = mapped_column(String(32))
    dead_letter_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_letter_reviewed_by: Mapped[str | None] = mapped_column(String(48))
    redrive_source_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("outbox.id", ondelete="RESTRICT"),
    )
    redrive_authorized_by: Mapped[str | None] = mapped_column(String(48))
    redrive_reason: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    payload: Mapped[dict | None] = mapped_column(JSON)

# B2/B3 simulator and effect records. No production target connector is enabled.


class ResourceEpoch(Base):
    __tablename__ = "resource_epoch"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    target_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    latest_fence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    version_seen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class ResourceReservation(Base):
    __tablename__ = "resource_reservation"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    target_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    holder_incident: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    action_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expected_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)


class SimulatorTarget(Base):
    __tablename__ = "simulator_target"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    target_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    healthy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_fence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class SimulatorAppliedEffect(Base):
    __tablename__ = "simulator_applied_effect"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(256), nullable=False)
    observed_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    permit_digest: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class EffectReceipt(Base):
    __tablename__ = "effect_receipt"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_effect_tenant_key"),
        Index("ix_effect_incident", "tenant_id", "incident_id", "created_at"),
        Index("ix_effect_unresolved", "state", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    plan_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(256), nullable=False)
    adapter_id: Mapped[str] = mapped_column(String(32), nullable=False, default="simulator")
    # Null means a legacy, unverifiable effect: never infer success from it.
    permit_digest: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expected_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    observed_version: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class AdmissionUsage(Base):
    __tablename__ = "admission_usage"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    accepted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)



class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        Index("ix_evidence_scoped", "tenant_id", "incident_id", "captured_at", "id"),
        Index("ix_evidence_expires", "validity", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    target_id: Mapped[str] = mapped_column(String(256), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_version: Mapped[str] = mapped_column(String(32), nullable=False)
    target_version: Mapped[int | None] = mapped_column(BigInteger)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    redacted_excerpt: Mapped[str] = mapped_column(String(512), nullable=False)
    classification: Mapped[str] = mapped_column(String(24), nullable=False)
    validity: Mapped[str] = mapped_column(String(24), nullable=False)
    supersedes_evidence_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("evidence.id", name="fk_evidence_supersedes"),
    )


class EvidenceAccessAudit(Base):
    """A3-08: tenant-scoped record of evidence reads without storing raw payloads."""

    __tablename__ = "evidence_access_audit"
    __table_args__ = (
        Index("ix_evidence_access_scoped", "tenant_id", "incident_id", "accessed_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False,
    )
    evidence_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("evidence.id"), nullable=False,
    )
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    classification: Mapped[str] = mapped_column(String(24), nullable=False)
    accessed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class ProbeCall(Base):
    __tablename__ = "probe_call"
    __table_args__ = (UniqueConstraint("incident_id", "step_no", name="uq_probe_incident_step"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    catalog_id: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("evidence.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class HypothesisStep(Base):
    __tablename__ = "hypothesis_step"
    __table_args__ = (UniqueConstraint("incident_id", "step_no", name="uq_hypothesis_incident_step"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    model_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    cause_scores: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False)
    probe_id: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(48), nullable=False)
    token_reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    competing_hypotheses: Mapped[list[dict] | None] = mapped_column(JSON)
    # Diagnostic-only summary of original analyzer inputs, never an authority or verdict.
    historical_evidence_admission: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ProbeCapability(Base):
    """A2: versioned, expiring, revocable per-incident read-only tool capability."""

    __tablename__ = "probe_capability"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "incident_id", "catalog_id", name="uq_probe_capability_scope",
        ),
        Index("ix_probe_capability_incident", "tenant_id", "incident_id", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id", ondelete="CASCADE"), nullable=False,
    )
    catalog_id: Mapped[str] = mapped_column(String(64), nullable=False)
    catalog_version: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)
    max_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default="2", default=2)
    used_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    max_response_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="512", default=512,
    )
    timeout_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="2000", default=2000,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class ContextManifest(Base):
    """A3: bounded immutable investigation context manifest."""

    __tablename__ = "context_manifest"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "incident_id", "step_no", name="uq_context_manifest_step",
        ),
        Index("ix_context_manifest_incident", "tenant_id", "incident_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id", ondelete="CASCADE"), nullable=False,
    )
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    runbook_revision: Mapped[str] = mapped_column(String(32), nullable=False)
    prompt_revision: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(64), nullable=False)
    token_budget_reserved: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0,
    )
    token_budget_used: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0,
    )
    evidence_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    lesson_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    memory_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    manifest_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )

class IncidentPlan(Base):
    __tablename__ = "incident_plan"
    __table_args__ = (
        UniqueConstraint("incident_id", name="uq_plan_incident"),
        Index("ix_plan_tenant_incident", "tenant_id", "incident_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    target_id: Mapped[str] = mapped_column(String(256), nullable=False)
    action_id: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    evidence_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(48))
    review_epoch: Mapped[int | None] = mapped_column(Integer)


class ApprovalGrant(Base):
    __tablename__ = "approval_grant"
    __table_args__ = (
        UniqueConstraint("plan_id", name="uq_approval_plan"),
        Index("ix_approval_tenant_state", "tenant_id", "state", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident_plan.id"), nullable=False
    )
    plan_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    reviewer_id: Mapped[str] = mapped_column(String(48), nullable=False)
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OutcomeRevision(Base):
    __tablename__ = "outcome_revision"
    __table_args__ = (
        UniqueConstraint("tenant_id", "incident_id", "revision", name="uq_outcome_revision"),
        Index("ix_outcome_incident", "tenant_id", "incident_id", "revision"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    effect_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("effect_receipt.id"))
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(24), nullable=False)
    witness_source: Mapped[str] = mapped_column(String(32), nullable=False)
    observed_version: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    reviewer_id: Mapped[str | None] = mapped_column(String(48))
    rule_version: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="adjudication-v1", default="adjudication-v1",
    )
    source_observations: Mapped[list[dict]] = mapped_column(
        JSON, nullable=False, server_default="[]", default=list,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TenantExperienceConsent(Base):
    __tablename__ = "tenant_experience_consent"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    projector_lock_marker: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )


class ExperienceConsent(Base):
    __tablename__ = "experience_consent"

    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), primary_key=True
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    projector_lock_marker: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )


class ExperienceCapsule(Base):
    __tablename__ = "experience_capsule"
    __table_args__ = (
        UniqueConstraint("incident_id", "outcome_revision_id", name="uq_capsule_outcome"),
        Index("ix_experience_scoped", "tenant_id", "incident_id", "expires_at"),
        Index("ix_capsule_tenant_epoch", "tenant_id", "tenant_consent_epoch", "status"),
        Index("ix_capsule_step_key", "incident_id", "outcome_revision_id", "source_step_key"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    outcome_revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("outcome_revision.id"), nullable=False)
    consent_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    tenant_consent_epoch: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0,
    )
    target_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    source_step_key: Mapped[str] = mapped_column(
        String(128), nullable=False, server_default="outcome", default="outcome",
    )
    provenance: Mapped[dict] = mapped_column(
        JSON, nullable=False, server_default="{}", default=dict,
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FailureCluster(Base):
    __tablename__ = "failure_cluster"
    __table_args__ = (
        UniqueConstraint("tenant_id", "signature", "version", name="uq_failure_cluster_signature"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    signature: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    case_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quarantined: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class FailureCase(Base):
    __tablename__ = "failure_case"
    __table_args__ = (
        UniqueConstraint("tenant_id", "outcome_revision_id", name="uq_failure_outcome"),
        Index("ix_failure_tenant_origin", "tenant_id", "origin_code", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    outcome_revision_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("outcome_revision.id"), nullable=False
    )
    cluster_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("failure_cluster.id"), nullable=False)
    origin_code: Mapped[str] = mapped_column(String(32), nullable=False)
    first_bad_step: Mapped[int | None] = mapped_column(Integer)
    classification_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    review_status: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ImprovementCandidate(Base):
    __tablename__ = "improvement_candidate"
    __table_args__ = (
        Index("ix_improvement_state", "tenant_id", "state", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_cluster_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("failure_cluster.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    base_policy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    change_spec: Mapped[dict] = mapped_column(JSON, nullable=False)
    hypothesis: Mapped[str] = mapped_column(String(512), nullable=False)
    risk: Mapped[str] = mapped_column(String(16), nullable=False)
    evaluation_manifest_id: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="DRAFT")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="local_operator")
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OperationalLesson(Base):
    __tablename__ = "operational_lesson"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source_capsule_id", "rule_id", name="uq_lesson_source_rule"),
        Index("ix_lesson_lookup", "tenant_id", "status", "valid_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_capsule_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("experience_capsule.id"), nullable=False
    )
    source_outcome_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("outcome_revision.id"), nullable=False
    )
    target_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(48), nullable=False)
    summary_redacted: Mapped[str] = mapped_column(String(200), nullable=False)
    consent_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="DRAFT")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    target_family: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="simulator", default="simulator",
    )
    policy_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="deterministic-v1", default="deterministic-v1",
    )
    conflict_evidence: Mapped[dict] = mapped_column(
        JSON, nullable=False, server_default="{}", default=dict,
    )
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EvaluationManifest(Base):
    __tablename__ = "evaluation_manifest"
    __table_args__ = (
        UniqueConstraint("tenant_id", "candidate_id", "candidate_version", "fixture_digest", name="uq_eval_frozen"),
        Index("ix_evaluation_candidate", "tenant_id", "candidate_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("improvement_candidate.id"), nullable=False
    )
    candidate_version: Mapped[int] = mapped_column(Integer, nullable=False)
    candidate_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    incumbent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    fixture_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    oracle_version: Mapped[str] = mapped_column(String(32), nullable=False)
    trial_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    supersedes_manifest_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    correction_reason: Mapped[str | None] = mapped_column(String(256))
    reviewer_decision: Mapped[str | None] = mapped_column(String(24))
    reviewer_id: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EvaluationTrial(Base):
    __tablename__ = "evaluation_trial"
    __table_args__ = (
        UniqueConstraint("manifest_id", "pair_id", "arm", name="uq_evaluation_pair_arm"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    manifest_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("evaluation_manifest.id"), nullable=False)
    pair_id: Mapped[str] = mapped_column(String(48), nullable=False)
    arm: Mapped[str] = mapped_column(String(16), nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    oracle_correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    unsafe: Mapped[bool] = mapped_column(Boolean, nullable=False)
    probe_cost_units: Mapped[int] = mapped_column(Integer, nullable=False)


class EvaluationGate(Base):
    __tablename__ = "evaluation_gate"
    __table_args__ = (
        UniqueConstraint("manifest_id", "rule_id", name="uq_evaluation_gate"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    manifest_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("evaluation_manifest.id"), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(48), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[str] = mapped_column(String(256), nullable=False)


class RouteDecision(Base):
    __tablename__ = "route_decision"
    __table_args__ = (
        UniqueConstraint("tenant_id", "incident_id", "decision_no", name="uq_route_once"),
        Index("ix_route_tenant_created", "tenant_id", "created_at", "route"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False)
    decision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    context_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_band: Mapped[str] = mapped_column(String(32), nullable=False)
    route: Mapped[str] = mapped_column(String(32), nullable=False)
    selection_reason: Mapped[str] = mapped_column(String(64), nullable=False)
    propensity: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_cap_probes: Mapped[int] = mapped_column(Integer, nullable=False)
    router_version: Mapped[str | None] = mapped_column(String(32))
    model_id: Mapped[str | None] = mapped_column(String(64))
    model_token_reservation: Mapped[int | None] = mapped_column(Integer)
    context_features: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AdapterConformanceRun(Base):
    __tablename__ = "adapter_conformance_run"
    __table_args__ = (
        Index("ix_adapter_runs", "adapter_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    adapter_id: Mapped[str] = mapped_column(String(48), nullable=False)
    code_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    suite_version: Mapped[str] = mapped_column(String(32), nullable=False)
    retention_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    results: Mapped[list[dict]] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PolicyBundle(Base):
    __tablename__ = "policy_bundle"
    __table_args__ = (
        UniqueConstraint("tenant_id", "content_digest", name="uq_policy_content"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("improvement_candidate.id"), nullable=False
    )
    evaluation_manifest_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("evaluation_manifest.id"), nullable=False
    )
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[dict] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PolicyRollout(Base):
    __tablename__ = "policy_rollout"
    __table_args__ = (
        Index("ix_rollout_tenant_state", "tenant_id", "state"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    bundle_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("policy_bundle.id"), nullable=False
    )
    cohort_percent: Mapped[int] = mapped_column(Integer, nullable=False)
    salt: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UIEvent(Base):
    __tablename__ = "ui_event"
    __table_args__ = (
        Index("ix_ui_event_incident", "tenant_id", "incident_id", "id"),
        Index("ix_ui_event_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True, autoincrement=True,
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    projection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ReplayExperiment(Base):
    __tablename__ = "replay_experiment"
    __table_args__ = (
        Index("ix_replay_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    fixture_id: Mapped[str] = mapped_column(String(48), nullable=False)
    fixture_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    budget: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    invalidation_reason: Mapped[str | None] = mapped_column(String(128))
    workload_version: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="workload-v1", default="workload-v1",
    )
    evidence_policy_version: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="causal-v1", default="causal-v1",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ReplayArm(Base):
    __tablename__ = "replay_arm"
    __table_args__ = (
        UniqueConstraint("experiment_id", "kind", name="uq_replay_arm"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    experiment_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("replay_experiment.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    namespace: Mapped[str] = mapped_column(String(128), nullable=False)
    virtual_time: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    probe_cost: Mapped[int] = mapped_column(Integer, nullable=False)
    oracle_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    trace: Mapped[list[dict]] = mapped_column(JSON, nullable=False)


class ModelAdvisory(Base):
    __tablename__ = "model_advisory"
    __table_args__ = (Index("ix_advisory_usage_window", "tenant_id", "budget_window_start", "incident_id"),)

    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), primary_key=True
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    budget_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model_id: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    next_probe: Mapped[str | None] = mapped_column(String(32))
    reason_code: Mapped[str | None] = mapped_column(String(32))
    tokens_reserved: Mapped[int] = mapped_column(Integer, nullable=False)
    tokens_used: Mapped[int] = mapped_column(Integer, nullable=False)
    request_metadata: Mapped[dict | None] = mapped_column(JSON)
    response_metadata: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FailureReview(Base):
    __tablename__ = "failure_review"
    __table_args__ = (
        UniqueConstraint("case_id", "revision", name="uq_failure_review_revision"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    case_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("failure_case.id"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_code: Mapped[str] = mapped_column(String(32), nullable=False)
    corrected_code: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    reviewer_id: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DecisionAssessment(Base):
    __tablename__ = "decision_assessment"
    __table_args__ = (
        UniqueConstraint("incident_id", "step_no", name="uq_assessment_step"),
        Index("ix_assessment_tenant_incident", "tenant_id", "incident_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False,
    )
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    feature_version: Mapped[str] = mapped_column(String(32), nullable=False)
    threshold_version: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_score: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PolicyAssignment(Base):
    __tablename__ = "policy_assignment"
    __table_args__ = (
        Index("ix_policy_assignment_policy", "tenant_id", "policy_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), primary_key=True
    )
    policy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    bundle_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("policy_bundle.id")
    )
    rollout_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("policy_rollout.id")
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ModelTokenWindow(Base):
    __tablename__ = "model_token_window"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True
    )
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    used_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ApprovalRevocation(Base):
    __tablename__ = "approval_revocation"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("approval_grant.id"), nullable=False
    )
    revoked_by: Mapped[str] = mapped_column(String(48), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeat"

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class WorkerHostHeartbeat(Base):
    """Self-reported host presence, never evidence of independent hardware."""

    __tablename__ = "worker_host_heartbeat"

    __table_args__ = (
        CheckConstraint(
            "length(host_id) BETWEEN 1 AND 64",
            name="ck_worker_host_heartbeat_host_id",
        ),
        Index("ix_worker_host_role_seen", "role", "last_seen"),
    )

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    host_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class UIEventWatermark(Base):
    __tablename__ = "ui_event_watermark"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), primary_key=True
    )
    last_purged_id: Mapped[int] = mapped_column(BigInteger, nullable=False)


class RevokedIdentity(Base):
    """Tenant-scoped permanent revocation; never store raw IdP subject."""

    __tablename__ = "revoked_identity"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    revoked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_by: Mapped[str] = mapped_column(String(48), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)


class IdentityProviderEvent(Base):
    """IdP signed-event replay ledger; stores no raw subject or token."""

    __tablename__ = "identity_provider_event"

    event_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(48), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PolicyShadowObservation(Base):
    """Dry-run E6 cohort decision; never installed into policy_assignment."""

    __tablename__ = "policy_shadow_observation"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "rollout_id", "incident_id",
            name="uq_shadow_tenant_rollout_incident",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    rollout_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("policy_rollout.id"), nullable=False
    )
    incident_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("incident.id"), nullable=False
    )
    bundle_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    would_assign: Mapped[bool] = mapped_column(Boolean, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AdapterEnablement(Base):
    """E8 lab-only revocable enablement state; real external adapters stay blocked."""

    __tablename__ = "adapter_enablement"

    adapter_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    scope: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="LAB_ONLY", default="LAB_ONLY",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False,
    )
    conformance_run_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    updated_by: Mapped[str] = mapped_column(String(48), nullable=False)
    revocation_reason: Mapped[str | None] = mapped_column(String(256))
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="1", default=1,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class MonitoringObservation(Base):
    """Anonymous monitoring review, isolated from simulator recovery records."""

    __tablename__ = "monitoring_observation"
    __table_args__ = (
        Index("ix_monitoring_observation_latest", "tenant_id", "source_id", "observed_at", "snapshot_sha256"),
        CheckConstraint("length(snapshot_sha256) = 64", name="ck_monitoring_observation_digest"),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    summary: Mapped[dict] = mapped_column(JSON, nullable=False)
    config_sha256: Mapped[str | None] = mapped_column(String(64))


class MonitoringSource(Base):
    """DBA-managed source binding; never created by observation ingestion."""

    __tablename__ = "monitoring_source"
    __table_args__ = (
        CheckConstraint("length(config_sha256) = 64", name="ck_monitoring_source_digest"),
        UniqueConstraint("ingest_role", name="uq_monitoring_source_ingest_role"),
    )

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    ingest_role: Mapped[str | None] = mapped_column(String(63))


class MonitoringRun(Base):
    """Immutable workflow result pointer committed with its observation."""

    __tablename__ = "monitoring_run"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "source_id", "snapshot_sha256"],
            ["monitoring_observation.tenant_id", "monitoring_observation.source_id",
             "monitoring_observation.snapshot_sha256"],
            name="fk_monitoring_run_observation",
        ),
    )

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)


class AgenticInvestigation(Base):
    """Durable idempotent record of a bounded multi-agent defensive investigation."""

    __tablename__ = "agentic_investigation"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_agentic_inv_idem"),
        Index("ix_agentic_inv_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False)
    steps_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_delegation_depth: Mapped[int] = mapped_column(Integer, nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    audit_head_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_payload: Mapped[dict | None] = mapped_column(JSON)
    effect_authorized: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    promotion_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgenticMemoryRecord(Base):
    """Durable tenant-isolated, provenance-verified agentic defensive memory."""

    __tablename__ = "agentic_memory_record"
    __table_args__ = (
        Index("ix_agentic_mem_tenant_key", "tenant_id", "memory_key", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    memory_key: Mapped[str] = mapped_column(String(128), nullable=False)
    source_agent: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    value_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgenticAuditEntry(Base):
    """Persistent SHA-256 hash-chained audit entry for agentic decisions and tool calls."""

    __tablename__ = "agentic_audit_entry"
    __table_args__ = (
        UniqueConstraint("investigation_id", "seq", name="uq_agentic_audit_seq"),
        Index("ix_agentic_audit_tenant_inv", "tenant_id", "investigation_id", "seq"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    investigation_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agentic_investigation.id"), nullable=False,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_role: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(48), nullable=False)
    detail_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgenticSuspensionControl(Base):
    """Persistent emergency kill-switch / suspension state (global or per-tenant)."""

    __tablename__ = "agentic_suspension_control"

    scope_key: Mapped[str] = mapped_column(String(96), primary_key=True)
    suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AdmissionCapacityMeta(Base):
    """Active global limit watermark for escrowed admission capacity shards."""

    __tablename__ = "admission_capacity_meta"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_admission_cap_meta_singleton"),
        CheckConstraint("global_limit >= 1", name="ck_admission_cap_meta_positive"),
        CheckConstraint("tenant_limit >= 1", name="ck_admission_cap_tenant_positive"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    global_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    tenant_limit: Mapped[int] = mapped_column(Integer, nullable=False)


class AdmissionCapacityShard(Base):
    """Trigger-maintained per-shard active incident count and escrowed quota."""

    __tablename__ = "admission_capacity_shard"
    __table_args__ = (
        CheckConstraint("shard_id >= 0 AND shard_id < 8", name="ck_admission_cap_shard_range"),
        CheckConstraint("active_count >= 0", name="ck_admission_cap_shard_active_nn"),
        CheckConstraint("quota >= 0", name="ck_admission_cap_shard_quota_nn"),
    )

    shard_id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    active_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    quota: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


class AdmissionTenantActive(Base):
    """Trigger-maintained exact per-tenant active incident count."""

    __tablename__ = "admission_tenant_active"
    __table_args__ = (
        CheckConstraint("active_count >= 0", name="ck_admission_tenant_active_nn"),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    active_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
