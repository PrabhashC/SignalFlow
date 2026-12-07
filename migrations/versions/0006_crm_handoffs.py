"""Track approval consumption and local mock task lifecycle."""

import sqlalchemy as sa
from alembic import op

revision = "0006_crm_handoffs"
down_revision = "0005_action_proposals"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "crm_handoffs",
        sa.Column(
            "proposal_id", sa.BigInteger(), sa.ForeignKey("action_proposals.id"), primary_key=True
        ),
        sa.Column(
            "workflow_id", sa.Uuid(), sa.ForeignKey("workflow_runs.id"), nullable=False, unique=True
        ),
        sa.Column(
            "approval_id",
            sa.BigInteger(),
            sa.ForeignKey("proposal_dispositions.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("overdue_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_crm_handoffs_due_at", "crm_handoffs", ["due_at"])


def downgrade():
    op.drop_table("crm_handoffs")
