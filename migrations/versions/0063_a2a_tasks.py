"""Persist peer-owned A2A admissions.

Revision ID: 0063_a2a_tasks
Revises: 0062_route_risk_band_width
"""
import sqlalchemy as sa
from alembic import op

revision = "0063_a2a_tasks"
down_revision = "0062_route_risk_band_width"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "a2a_task",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("owner", sa.String(64), nullable=False),
        sa.Column("message_id", sa.String(128), nullable=False),
        sa.Column("skill", sa.String(32), nullable=False),
        sa.Column("resource", sa.String(256), nullable=False),
        sa.Column("binding", sa.String(64)),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incident.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "owner", "message_id", name="uq_a2a_message"),
    )
    op.create_index("ix_a2a_owner_created", "a2a_task", ["tenant_id", "owner", "created_at", "id"])


def downgrade():
    op.drop_index("ix_a2a_owner_created", table_name="a2a_task")
    op.drop_table("a2a_task")
