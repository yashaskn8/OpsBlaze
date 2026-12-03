"""Widen route_decision.risk_band to hold elevated routing risk band identifiers."""

import sqlalchemy as sa
from alembic import op

revision = "0062_route_risk_band_width"
down_revision = "0061_incident_coordination"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "route_decision",
        "risk_band",
        existing_type=sa.String(16),
        type_=sa.String(32),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "route_decision",
        "risk_band",
        existing_type=sa.String(32),
        type_=sa.String(16),
        existing_nullable=False,
    )
