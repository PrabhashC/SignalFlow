"""Store append-only operator feedback for delivered mock tasks."""

import sqlalchemy as sa
from alembic import op

revision = "0007_handoff_feedback"
down_revision = "0006_crm_handoffs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "handoff_feedback",
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "proposal_id",
            sa.BigInteger(),
            sa.ForeignKey("crm_handoffs.proposal_id"),
            nullable=False,
        ),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("outcome", sa.String(25), nullable=False),
        sa.Column("note", sa.String(255), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_handoff_feedback_proposal", "handoff_feedback", ["proposal_id", "recorded_at"]
    )


def downgrade():
    op.drop_table("handoff_feedback")
