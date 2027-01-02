"""Retain a bounded decision-time diagnostic ledger on new hypothesis steps."""

from alembic import op
import sqlalchemy as sa

revision = "0068_historical_admission"
down_revision = "0067_projector_evidence_check"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("hypothesis_step", sa.Column(
        "historical_evidence_admission", sa.JSON(none_as_null=True), nullable=True,
    ))


def downgrade() -> None:
    # A rollback may remove an unused column, but must not erase retained
    # diagnostic receipts silently.
    bind = op.get_bind()
    if bind.execute(sa.text(
        "SELECT 1 FROM hypothesis_step WHERE historical_evidence_admission IS NOT NULL LIMIT 1"
    )).scalar() is not None:
        raise RuntimeError("historical admission receipts must be retained before schema rollback")
    op.drop_column("hypothesis_step", "historical_evidence_admission")
