"""Append-only operator coordination, separate from recovery authority."""

import sqlalchemy as sa
from alembic import op

revision = "0061_incident_coordination"
down_revision = "0060_monitoring_run"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "incident_coordination",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("severity", sa.String(4), nullable=True),
        sa.Column("owner_team", sa.String(64), nullable=True),
        sa.Column("ack_target_minutes", sa.Integer(), nullable=True),
        sa.Column("resolve_target_minutes", sa.Integer(), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("changed_by", sa.String(48), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision >= 1 AND revision <= 1000", name="ck_coord_revision"),
        sa.CheckConstraint("severity IS NULL OR severity IN ('SEV1','SEV2','SEV3','SEV4')", name="ck_coord_severity"),
        sa.CheckConstraint("ack_target_minutes IS NULL OR ack_target_minutes BETWEEN 1 AND 43200", name="ck_coord_ack_target"),
        sa.CheckConstraint("resolve_target_minutes IS NULL OR resolve_target_minutes BETWEEN 1 AND 43200", name="ck_coord_resolve_target"),
        sa.CheckConstraint("ack_target_minutes IS NULL OR resolve_target_minutes IS NULL OR ack_target_minutes <= resolve_target_minutes", name="ck_coord_target_order"),
    )
    op.execute("ALTER TABLE public.incident_coordination ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("incident_coordination")
