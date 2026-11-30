"""Preserve the typed operator handoff reason in the incident snapshot."""

import sqlalchemy as sa
from alembic import op

revision = "0057_operator_handoff_reason"
down_revision = "0056_advisory_usage_window"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("incident", sa.Column("operator_handoff_reason", sa.String(length=32), nullable=True))
    op.execute("""
        UPDATE incident
        SET operator_handoff_reason = handoff.reason
        FROM (
            SELECT DISTINCT ON (incident_id) incident_id, payload->>'reason_code' AS reason
            FROM outbox
            WHERE kind = 'OPERATOR_HANDOFF'
            ORDER BY incident_id, id DESC
        ) AS handoff
        WHERE incident.id = handoff.incident_id
          AND handoff.reason IN (
              'LOW_CONFIDENCE', 'STALE_EVIDENCE', 'UNRESOLVED_EFFECT',
              'POLICY_BOUNDARY', 'OPERATOR_REQUESTED'
          )
    """)


def downgrade() -> None:
    op.drop_column("incident", "operator_handoff_reason")
