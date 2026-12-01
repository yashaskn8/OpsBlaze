"""Persist anonymous read-only monitoring summaries."""

import sqlalchemy as sa
from alembic import op

revision = "0058_monitoring_observation"
down_revision = "0057_operator_handoff_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_observation",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("source_id", sa.String(64), primary_key=True),
        sa.Column("snapshot_sha256", sa.String(64), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.CheckConstraint("length(snapshot_sha256) = 64", name="ck_monitoring_observation_digest"),
    )
    op.create_index("ix_monitoring_observation_latest", "monitoring_observation",
                    ["tenant_id", "source_id", "observed_at", "snapshot_sha256"])
    # No non-owner policy or projector grant. The existing application owner
    # bypasses RLS; application queries must still explicitly scope tenants.
    op.execute("ALTER TABLE monitoring_observation ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("monitoring_observation")
