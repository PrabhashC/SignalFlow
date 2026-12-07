"""Create the durable source-event inbox."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_inbox"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "source_events",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("source", sa.String(100), nullable=False),
        sa.Column("external_event_id", sa.String(255), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("raw_payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("source", "external_event_id", name="uq_source_event_identity"),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_source_events_status",
        ),
    )
    op.create_index("ix_source_events_queue", "source_events", ["status", "received_at"])


def downgrade():
    op.drop_index("ix_source_events_queue", table_name="source_events")
    op.drop_table("source_events")
