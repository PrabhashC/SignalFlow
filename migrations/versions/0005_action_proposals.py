"""Store recommendation revisions and operator dispositions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_action_proposals"
down_revision = "0004_review_decisions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "action_proposals",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "review_id", sa.BigInteger(), sa.ForeignKey("review_decisions.id"), nullable=False
        ),
        sa.Column("context_key", sa.String(64), nullable=False),
        sa.Column("snapshot_id", sa.String(64), nullable=False),
        sa.Column("version", sa.String(60), nullable=False),
        sa.Column("original", JSONB(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
    )
    op.create_index("ix_action_proposals_context_id", "action_proposals", ["context_key", "id"])
    op.create_table(
        "proposal_dispositions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "proposal_id", sa.BigInteger(), sa.ForeignKey("action_proposals.id"), nullable=False
        ),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_proposal_dispositions_proposal_id", "proposal_dispositions", ["proposal_id", "id"]
    )


def downgrade():
    op.drop_table("proposal_dispositions")
    op.drop_table("action_proposals")
