from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gtm_engine.db import Base


class SourceEvent(Base):
    """Durable event identity and original validated submission."""

    __tablename__ = "source_events"
    __table_args__ = (
        UniqueConstraint("source", "external_event_id", name="uq_source_event_identity"),
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_source_events_status",
        ),
        Index("ix_source_events_queue", "status", "received_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    attempts: Mapped[int] = mapped_column(server_default="0")
    attempts_in_cycle: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    duplicate_count: Mapped[int] = mapped_column(server_default="0")
    source: Mapped[str] = mapped_column(String(100))
    external_event_id: Mapped[str] = mapped_column(String(255))
    event_type: Mapped[str] = mapped_column(String(100))
    raw_payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str | None] = mapped_column(String(255))
    domain: Mapped[str] = mapped_column(String(255), unique=True)
    source_event_id: Mapped[UUID] = mapped_column(ForeignKey("source_events.id"))


class Contact(Base):
    __tablename__ = "contacts"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(255), unique=True)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    source_event_id: Mapped[UUID] = mapped_column(ForeignKey("source_events.id"))


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'awaiting_actions', 'completed', 'needs_review', "
            "'rejected', 'failed')",
            name="ck_workflow_status",
        ),
        CheckConstraint(
            "decision IS NULL OR decision IN ('qualified', 'rejected', 'needs_review')",
            name="ck_workflow_decision",
        ),
    )
    # One workflow per event; its ID is also the event/correlation ID.
    id: Mapped[UUID] = mapped_column(ForeignKey("source_events.id"), primary_key=True)
    generation: Mapped[int] = mapped_column(server_default="0")
    status: Mapped[str] = mapped_column(String(30), server_default="pending")
    decision: Mapped[str | None] = mapped_column(String(20))
    reasons: Mapped[list] = mapped_column(JSONB, default=list)
    rules_version: Mapped[str | None] = mapped_column(String(100))
    rules_digest: Mapped[str | None] = mapped_column(String(64))
    rules_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    organization_id: Mapped[UUID | None] = mapped_column(ForeignKey("organizations.id"))
    contact_id: Mapped[UUID | None] = mapped_column(ForeignKey("contacts.id"))
    owner: Mapped[str | None] = mapped_column(String(255))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))


class ActionOutbox(Base):
    __tablename__ = "action_outbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'retry', 'succeeded', 'failed', 'cancelled')",
            name="ck_action_status",
        ),
        Index("ix_action_queue", "status", "next_attempt_at"),
        CheckConstraint("attempts >= 0", name="ck_action_attempts"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workflow_id: Mapped[UUID] = mapped_column(ForeignKey("workflow_runs.id"), index=True)
    action_key: Mapped[str] = mapped_column(String(255), unique=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSONB)
    position: Mapped[int] = mapped_column()
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    attempts: Mapped[int] = mapped_column(server_default="0")
    attempts_in_cycle: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    error_code: Mapped[str | None] = mapped_column(String(80))
    external_id: Mapped[str | None] = mapped_column(String(255))


class AuditEntry(Base):
    __tablename__ = "audit_entries"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workflow_id: Mapped[UUID] = mapped_column(ForeignKey("workflow_runs.id"), index=True)
    step: Mapped[str] = mapped_column(String(80))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CRMMapping(Base):
    __tablename__ = "crm_mappings"
    entity_kind: Mapped[str | None] = mapped_column(String(40))
    internal_id: Mapped[UUID | None] = mapped_column()
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    entity_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), server_default="mock")
    external_id: Mapped[str] = mapped_column(String(255), unique=True)


class MockRecord(Base):
    __tablename__ = "mock_crm_records"
    entity_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(255), unique=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSONB)


class MockReceipt(Base):
    # Deliberately no FK into the workflow transaction: represents an external system.
    __tablename__ = "mock_crm_receipts"
    action_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(255))


class MockAttempt(Base):
    __tablename__ = "mock_crm_attempts"
    action_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    attempts: Mapped[int] = mapped_column()


class Ruleset(Base):
    __tablename__ = "rulesets"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[str] = mapped_column(String(100), index=True)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OperatorRequest(Base):
    __tablename__ = "operator_requests"
    request_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    workflow_id: Mapped[UUID] = mapped_column(ForeignKey("workflow_runs.id"), index=True)
    operation: Mapped[str] = mapped_column(String(20))
    request_digest: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkerState(Base):
    __tablename__ = "worker_states"
    worker_id: Mapped[UUID] = mapped_column(primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rules_digest: Mapped[str] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(80))


class ReviewDecision(Base):
    """Append-only decisions against a frozen LeadForge review queue."""

    __tablename__ = "review_decisions"
    __table_args__ = (
        Index("ix_review_decisions_scope_id", "scope", "id"),
        CheckConstraint(
            "action IN ('select', 'defer', 'override')", name="ck_review_decisions_action"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[UUID] = mapped_column(unique=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    scope: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(100))
    lead_id: Mapped[str] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(255))
    snapshot_id: Mapped[str] = mapped_column(String(64))
    policy: Mapped[dict] = mapped_column(JSONB)
    replaces_id: Mapped[int | None] = mapped_column(ForeignKey("review_decisions.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )


class ActionProposal(Base):
    """Original recommendation and current review revision."""

    __tablename__ = "action_proposals"
    __table_args__ = (Index("ix_action_proposals_context_id", "context_key", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("review_decisions.id"))
    context_key: Mapped[str] = mapped_column(String(64))
    snapshot_id: Mapped[str] = mapped_column(String(64))
    version: Mapped[str] = mapped_column(String(60))
    original: Mapped[dict] = mapped_column(JSONB)
    payload: Mapped[dict] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(server_default="1")
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )


class ProposalDisposition(Base):
    """Append-only record of edits and operator dispositions."""

    __tablename__ = "proposal_dispositions"
    __table_args__ = (Index("ix_proposal_dispositions_proposal_id", "proposal_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("action_proposals.id"))
    actor: Mapped[str] = mapped_column(String(100))
    decision: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(255))
    revision: Mapped[int] = mapped_column()
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )


class CRMHandoff(Base):
    """One consumed approval and local task lifecycle per proposal."""

    __tablename__ = "crm_handoffs"
    __table_args__ = (Index("ix_crm_handoffs_due_at", "due_at"),)

    proposal_id: Mapped[int] = mapped_column(ForeignKey("action_proposals.id"), primary_key=True)
    workflow_id: Mapped[UUID] = mapped_column(ForeignKey("workflow_runs.id"), unique=True)
    approval_id: Mapped[int] = mapped_column(ForeignKey("proposal_dispositions.id"), unique=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    overdue_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HandoffFeedback(Base):
    """Operator-observed feedback linked to a mock task. Never a training label."""

    __tablename__ = "handoff_feedback"
    __table_args__ = (Index("ix_handoff_feedback_proposal", "proposal_id", "recorded_at"),)

    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("crm_handoffs.proposal_id"))
    request_digest: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(100))
    outcome: Mapped[str] = mapped_column(String(25))
    note: Mapped[str] = mapped_column(String(255))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
