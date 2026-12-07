"""Store the append-only LeadForge workbench decision history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004_review_decisions"
down_revision = "0003_operations"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "review_decisions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("request_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("lead_id", sa.String(120), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("snapshot_id", sa.String(64), nullable=False),
        sa.Column("policy", JSONB(), nullable=False),
        sa.Column("replaces_id", sa.BigInteger(), sa.ForeignKey("review_decisions.id")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action IN ('select', 'defer', 'override')",
            name="ck_review_decisions_action",
        ),
    )
    op.create_index("ix_review_decisions_scope_id", "review_decisions", ["scope", "id"])


def downgrade():
    op.drop_table("review_decisions")
