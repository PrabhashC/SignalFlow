"""Operational observations from the mock workflow, separate from benchmark labels."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
from statistics import median
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from gtm_engine.models import (
    ActionProposal,
    AuditEntry,
    CRMHandoff,
    HandoffFeedback,
    ProposalDisposition,
    ReviewDecision,
    SourceEvent,
)
from gtm_engine.prioritization.data import digest_json
from gtm_engine.prioritization.handoffs import describe
from gtm_engine.prioritization.workbench import ACTOR
from gtm_engine.schemas import Contract, Text


class FeedbackConflict(ValueError):
    pass


class FeedbackRequest(Contract):
    request_id: UUID
    outcome: Literal["useful", "not_useful", "needs_changes"]
    note: Text
    observed_at: AwareDatetime | None = None


def feedback_event(row: HandoffFeedback) -> dict:
    return {
        key: getattr(row, key)
        for key in (
            "request_id",
            "proposal_id",
            "actor",
            "outcome",
            "note",
            "observed_at",
            "recorded_at",
        )
    }


def record(session: Session, proposal_id: int, request: FeedbackRequest) -> dict:
    handoff = session.get(CRMHandoff, proposal_id)
    if handoff is None:
        raise LookupError("Handoff not found")
    if describe(session, handoff)["delivery"] != "succeeded":
        raise FeedbackConflict("Feedback requires a delivered mock task")
    now = datetime.now(UTC)
    observed = request.observed_at.astimezone(UTC) if request.observed_at else None
    source = session.get(SourceEvent, handoff.workflow_id)
    if observed and not source.received_at <= observed <= now:
        raise FeedbackConflict("Observation must be between handoff creation and now")
    fingerprint = digest_json(
        [
            proposal_id,
            request.outcome,
            request.note,
            observed.isoformat() if observed else None,
        ]
    )
    created = session.scalar(
        insert(HandoffFeedback)
        .values(
            request_id=request.request_id,
            proposal_id=proposal_id,
            request_digest=fingerprint,
            actor=ACTOR,
            outcome=request.outcome,
            note=request.note,
            observed_at=observed or now,
        )
        .on_conflict_do_nothing(index_elements=[HandoffFeedback.request_id])
        .returning(HandoffFeedback.request_id)
    )
    row = session.get(HandoffFeedback, request.request_id)
    if row.request_digest != fingerprint:
        raise FeedbackConflict("Feedback ID already belongs to a different observation")
    return {"duplicate": created is None, "feedback": feedback_event(row)}


def trail(session: Session, proposal_id: int) -> dict:
    proposal = session.get(ActionProposal, proposal_id)
    if proposal is None:
        raise LookupError("Proposal not found")
    review = session.get(ReviewDecision, proposal.review_id)
    handoff = session.get(CRMHandoff, proposal_id)
    reviews = session.scalars(
        select(ReviewDecision).where(
            ReviewDecision.scope == review.scope,
            or_(
                ReviewDecision.lead_id == review.lead_id,
                ReviewDecision.replaces_id.in_(
                    select(ReviewDecision.id).where(
                        ReviewDecision.scope == review.scope,
                        ReviewDecision.lead_id == review.lead_id,
                    )
                ),
            ),
        )
    )
    dispositions = session.scalars(
        select(ProposalDisposition).where(ProposalDisposition.proposal_id == proposal_id)
    )
    events = [
        {
            "type": f"review_{entry.action}",
            "id": entry.id,
            "at": entry.created_at,
            "actor": entry.actor,
            "reason": entry.reason,
            "lead_id": entry.lead_id,
            "snapshot": entry.snapshot_id,
            "replaces": entry.replaces_id,
        }
        for entry in reviews
    ]
    events.append(
        {
            "type": "proposal_created",
            "id": proposal.id,
            "at": proposal.created_at,
            "version": proposal.version,
            "snapshot": proposal.snapshot_id,
        }
    )
    events.extend(
        {
            "type": f"proposal_{entry.decision}",
            "id": entry.id,
            "at": entry.created_at,
            "actor": entry.actor,
            "reason": entry.reason,
            "revision": entry.revision,
        }
        for entry in dispositions
    )
    observations = []
    if handoff:
        events.extend(
            {"type": entry.step, "id": entry.id, "at": entry.occurred_at, "detail": entry.detail}
            for entry in session.scalars(
                select(AuditEntry).where(AuditEntry.workflow_id == handoff.workflow_id)
            )
        )
        observations = [
            feedback_event(entry)
            for entry in session.scalars(
                select(HandoffFeedback)
                .where(HandoffFeedback.proposal_id == proposal_id)
                .order_by(
                    HandoffFeedback.observed_at,
                    HandoffFeedback.recorded_at,
                    HandoffFeedback.request_id,
                )
            )
        ]
    return {
        "proposal_id": proposal_id,
        "lead_id": review.lead_id,
        "snapshot_id": proposal.snapshot_id,
        "recommendation_version": proposal.version,
        "review_id": review.id,
        "workflow_id": handoff.workflow_id if handoff else None,
        "events": sorted(events, key=lambda item: (item["at"], item["id"], item["type"])),
        "feedback": observations,
    }


def evaluate(session: Session, start: datetime, end: datetime) -> dict:
    reviews = session.execute(
        select(ReviewDecision.id, ReviewDecision.action).where(
            ReviewDecision.created_at.between(start, end)
        )
    ).all()
    proposals = session.scalars(
        select(ActionProposal.id).where(ActionProposal.created_at.between(start, end))
    ).all()
    dispositions = session.scalars(
        select(ProposalDisposition).where(
            ProposalDisposition.proposal_id.in_(proposals),
            ProposalDisposition.created_at <= end,
        )
    ).all()
    handoffs = session.execute(
        select(CRMHandoff, ProposalDisposition.created_at)
        .join(SourceEvent, SourceEvent.id == CRMHandoff.workflow_id)
        .join(ProposalDisposition, ProposalDisposition.id == CRMHandoff.approval_id)
        .where(SourceEvent.received_at.between(start, end))
    ).all()
    audit = defaultdict(list)
    for entry in session.scalars(
        select(AuditEntry)
        .where(
            AuditEntry.workflow_id.in_([item.workflow_id for item, _ in handoffs]),
            AuditEntry.occurred_at <= end,
        )
        .order_by(AuditEntry.occurred_at, AuditEntry.id)
    ):
        audit[entry.workflow_id].append(entry)
    observations = session.scalars(
        select(HandoffFeedback).where(HandoffFeedback.recorded_at.between(start, end))
    ).all()
    decisions = Counter(row.decision for row in dispositions)
    terminal_count = sum(decisions[key] for key in ("approve", "reject", "defer"))
    steps = Counter()
    delivery_seconds = []
    observed_proposals = {row.proposal_id for row in observations}
    delivered = completed = queued = retried = without_feedback = 0
    for item, approved_at in handoffs:
        entries = audit[item.workflow_id]
        steps.update(entry.step for entry in entries)
        queued += any(entry.step == "handoff_enqueued" for entry in entries)
        retried += any(entry.step == "action_retry" for entry in entries)
        receipt = next(
            (entry for entry in entries if entry.step in {"action_succeeded", "action_reconciled"}),
            None,
        )
        if receipt:
            delivered += 1
            without_feedback += item.proposal_id not in observed_proposals
            completed += bool(item.completed_at and item.completed_at <= end)
            delivery_seconds.append((receipt.occurred_at - approved_at).total_seconds())
    duplicate_count = steps["handoff_duplicate_prevented"]
    return {
        "evidence": "Local operator and mock CRM activity",
        "window": {"from": start, "through": end, "timezone": "UTC"},
        "counts": {
            "review_decisions": len(reviews),
            "proposals": len(proposals),
            "pending_disposition": len(proposals) - terminal_count,
            "handoffs": len(handoffs),
            "queued_handoffs": queued,
            "missing_delivery_receipt": len(handoffs) - delivered,
            "incomplete_delivered_tasks": delivered - completed,
            "delivered_tasks_without_feedback": without_feedback,
            "retry_events": steps["action_retry"],
            "overdue_events": steps["handoff_task_overdue"],
            "feedback_observations": len(observations),
        },
        "rates": {
            "approval": {"numerator": decisions["approve"], "denominator": terminal_count},
            "override": {
                "numerator": sum(action == "override" for _, action in reviews),
                "denominator": len(reviews),
            },
            "completion": {"numerator": completed, "denominator": delivered},
            "duplicate_prevention": {
                "numerator": duplicate_count,
                "denominator": len(handoffs) + duplicate_count,
            },
            "delivery": {"numerator": delivered, "denominator": len(handoffs)},
            "retry": {"numerator": retried, "denominator": queued},
        },
        "approval_to_receipt_seconds": {
            "median": median(delivery_seconds) if delivery_seconds else None,
            "observed": len(delivery_seconds),
            "handoffs": len(handoffs),
        },
        "source_ids": {
            "review_ids": [key for key, _ in sorted(reviews)],
            "proposal_ids": sorted(proposals),
            "handoff_workflow_ids": sorted(str(item.workflow_id) for item, _ in handoffs),
            "disposition_ids": sorted(item.id for item in dispositions),
            "workflow_audit_ids": sorted(
                entry.id for entries in audit.values() for entry in entries
            ),
            "feedback_ids": sorted(str(item.request_id) for item in observations),
        },
    }
