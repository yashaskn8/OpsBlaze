"""Retain bounded provenance and settlement metadata for advisory attempts."""

from alembic import op
import sqlalchemy as sa

revision = "0055_advisory_metadata"
down_revision = "0054_evidence_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_advisory", sa.Column("request_metadata", sa.JSON(), nullable=True))
    op.add_column("model_advisory", sa.Column("response_metadata", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_advisory", "response_metadata")
    op.drop_column("model_advisory", "request_metadata")
