"""Register approved monitoring sources; do not retroactively trust old summaries."""

import sqlalchemy as sa
from alembic import op

revision = "0059_monitoring_source"
down_revision = "0058_monitoring_observation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_source",
        sa.Column("source_id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.CheckConstraint("length(config_sha256) = 64", name="ck_monitoring_source_digest"),
    )
    op.execute("ALTER TABLE monitoring_source ENABLE ROW LEVEL SECURITY")
    op.add_column("monitoring_observation", sa.Column("config_sha256", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("monitoring_observation", "config_sha256")
    op.drop_table("monitoring_source")
