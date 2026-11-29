"""Index tenant-scoped advisory usage reconciliation by UTC minute."""

from alembic import op

revision = "0056_advisory_usage_window"
down_revision = "0055_advisory_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_advisory_usage_window", "model_advisory", ["tenant_id", "budget_window_start", "incident_id"])


def downgrade() -> None:
    op.drop_index("ix_advisory_usage_window", table_name="model_advisory")
