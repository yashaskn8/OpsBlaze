"""Persist durable agentic investigations, memory, audit chain and suspension controls.

Revision ID: 0064_durable_agentic_defense
Revises: 0063_a2a_tasks
"""

import sqlalchemy as sa
from alembic import op

revision = "0064_durable_agentic_defense"
down_revision = "0063_a2a_tasks"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agentic_investigation",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("max_steps", sa.Integer(), nullable=False),
        sa.Column("steps_used", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_delegation_depth", sa.Integer(), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("audit_head_hash", sa.String(64), nullable=False),
        sa.Column("result_payload", sa.JSON(), nullable=True),
        sa.Column("effect_authorized", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("promotion_eligible", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_agentic_inv_idem"),
    )
    op.create_index("ix_agentic_inv_tenant_created", "agentic_investigation", ["tenant_id", "created_at"])

    op.create_table(
        "agentic_memory_record",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("memory_key", sa.String(128), nullable=False),
        sa.Column("source_agent", sa.String(64), nullable=False),
        sa.Column("provenance_sha256", sa.String(64), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("value_payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agentic_mem_tenant_key", "agentic_memory_record", ["tenant_id", "memory_key", "created_at"])

    op.create_table(
        "agentic_audit_entry",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), sa.ForeignKey("agentic_investigation.id"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("agent_role", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("status", sa.String(48), nullable=False),
        sa.Column("detail_payload", sa.JSON(), nullable=False),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("entry_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("investigation_id", "seq", name="uq_agentic_audit_seq"),
    )
    op.create_index("ix_agentic_audit_tenant_inv", "agentic_audit_entry", ["tenant_id", "investigation_id", "seq"])

    op.create_table(
        "agentic_suspension_control",
        sa.Column("scope_key", sa.String(96), primary_key=True),
        sa.Column("suspended", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("reason", sa.String(256), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("agentic_suspension_control")
    op.drop_index("ix_agentic_audit_tenant_inv", table_name="agentic_audit_entry")
    op.drop_table("agentic_audit_entry")
    op.drop_index("ix_agentic_mem_tenant_key", table_name="agentic_memory_record")
    op.drop_table("agentic_memory_record")
    op.drop_index("ix_agentic_inv_tenant_created", table_name="agentic_investigation")
    op.drop_table("agentic_investigation")
