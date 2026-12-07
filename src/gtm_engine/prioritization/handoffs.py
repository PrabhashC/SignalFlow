"""Approval consumption, existing outbox delivery, and local mock task lifecycle."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import Field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from gtm_engine.domain.rules import RuleConfig, route
from gtm_engine.models import (
    ActionOutbox,
    ActionProposal,
    CRMHandoff,
    ProposalDisposition,
    SourceEvent,
    WorkflowRun,
)
from gtm_engine.prioritization.data import digest_json
from gtm_engine.prioritization.recommendations import (
    Payload,
    RecommendationConflict,
    selected_snapshot,
    validate_evidence,
)
from gtm_engine.prioritization.workbench import ACTOR
from gtm_engine.rulesets import register_rules
from gtm_engine.schemas import Contract, Text
from gtm_engine.workflow import audit

SOURCE = "approved_leadforge_handoff"


class DispatchRequest(Contract):
    revision: int = Field(ge=1)
    payload_digest: Text
    demo_failure: Literal["none", "transient_once", "permanent"] = "none"


class CompleteRequest(Contract):
    reason: Text


def describe(session: Session, handoff: CRMHandoff) -> dict:
    run = session.get(WorkflowRun, handoff.workflow_id)
    action = session.scalar(
        select(ActionOutbox).where(ActionOutbox.workflow_id == handoff.workflow_id)
    )
    task = "unavailable"
    if action and action.status == "succeeded":
        task = "completed" if handoff.completed_at else "overdue" if handoff.overdue_at else "open"
    return {
        "proposal_id": handoff.proposal_id,
        "approval_id": handoff.approval_id,
        "workflow_id": run.id,
        "trace_url": f"/v1/events/{run.id}/trace",
        "owner": run.owner,
        "delivery": action.status if action else run.status,
        "attempts": action.attempts if action else 0,
        "error_code": run.error_code or (action.error_code if action else None),
        "external_id": action.external_id if action else None,
        "task": task,
        "due_at": handoff.due_at,
        "overdue_at": handoff.overdue_at,
        "completed_at": handoff.completed_at,
    }


def approve_version(proposal: ActionProposal, request: DispatchRequest) -> None:
    if (
        proposal.status != "approved"
        or proposal.revision != request.revision
        or digest_json(proposal.payload) != request.payload_digest
    ):
        raise RecommendationConflict("The exact approved payload revision is required")


def duplicate_dispatch(session: Session, handoff: CRMHandoff) -> dict:
    audit(session, handoff.workflow_id, "handoff_duplicate_prevented", actor=ACTOR)
    return describe(session, handoff) | {"duplicate": True}


def dispatch(session: Session, proposal_id: int, request: DispatchRequest, rules: RuleConfig):
    proposal = session.get(ActionProposal, proposal_id)
    if proposal is None:
        raise LookupError("Proposal not found")
    approve_version(proposal, request)
    existing = session.get(CRMHandoff, proposal_id)
    if existing:
        return duplicate_dispatch(session, existing)

    # Use the same cohort lock as review edits and proposal approval.
    review, snapshot = selected_snapshot(session, proposal.review_id)
    session.refresh(proposal)
    approve_version(proposal, request)
    existing = session.get(CRMHandoff, proposal_id)
    if existing:
        return duplicate_dispatch(session, existing)
    approval = session.scalar(
        select(ProposalDisposition)
        .where(ProposalDisposition.proposal_id == proposal_id)
        .order_by(ProposalDisposition.id.desc())
        .limit(1)
    )
    if (
        approval is None
        or approval.decision != "approve"
        or approval.revision != proposal.revision
        or approval.payload != proposal.payload
        or snapshot["snapshot_id"] != proposal.snapshot_id
        or snapshot["score"]["status"] != "Scored"
    ):
        raise RecommendationConflict("Approval or dispatch eligibility cannot be verified")
    payload = Payload.model_validate(approval.payload)
    validate_evidence(payload, snapshot)

    account = snapshot.get("account")
    identity = account["fields"].get("account_id") if account else None
    owner = route(identity, rules) if identity else None
    now = datetime.now(UTC)
    due_at = now + timedelta(days=2) if owner else None
    run_id = uuid4()
    key = f"approved-proposal:{proposal_id}:{proposal.revision}"
    provenance = {
        "proposal_id": proposal_id,
        "approval_id": approval.id,
        "revision": proposal.revision,
        "proposal_version": proposal.version,
        "approved_payload_digest": request.payload_digest,
        "review_id": review.id,
        "snapshot_id": review.snapshot_id,
        "ranking_policy": review.policy,
        "lead_id": review.lead_id,
    }
    session.add(
        SourceEvent(
            id=run_id,
            source=SOURCE,
            external_event_id=key,
            event_type="approved_task_handoff",
            status="completed",
            raw_payload={**provenance, "submitted_at": now.isoformat()},
        )
    )
    register_rules(session, rules)
    session.flush()
    session.add(
        WorkflowRun(
            id=run_id,
            status="awaiting_actions" if owner else "needs_review",
            decision="qualified" if owner else "needs_review",
            reasons=["approved_task_handoff" if owner else "no_eligible_owner"],
            owner=owner,
            finished_at=None if owner else now,
            rules_version=rules.version,
            rules_digest=rules.digest,
            rules_snapshot=rules.model_dump(mode="json"),
        )
    )
    session.flush()
    handoff = CRMHandoff(
        proposal_id=proposal_id,
        approval_id=approval.id,
        workflow_id=run_id,
        due_at=due_at,
    )
    session.add(handoff)
    audit(session, run_id, "handoff_approval_consumed", **provenance, actor=ACTOR)
    if owner:
        audit(session, run_id, "handoff_owner_assigned", owner=owner, rules_version=rules.version)
        session.add(
            ActionOutbox(
                workflow_id=run_id,
                action_key=key,
                kind="create_followup_task",
                position=0,
                payload={
                    "entity_key": f"followup:{run_id}",
                    "owner": owner,
                    "due_at": due_at.isoformat(),
                    "summary": payload.title,
                    "approved_action": approval.payload,
                    "evidence_refs": payload.evidence_refs,
                    "open_questions": proposal.original["missing_information"],
                    "provenance": provenance,
                    "demo_failure": request.demo_failure,
                },
            )
        )
        audit(session, run_id, "handoff_enqueued", action_key=key, due_at=due_at.isoformat())
    else:
        audit(session, run_id, "handoff_needs_review", reason="no_eligible_owner")
    session.flush()
    return describe(session, handoff) | {"duplicate": False}


def mark_complete(session: Session, proposal_id: int, request: CompleteRequest):
    handoff = session.get(CRMHandoff, proposal_id, with_for_update=True)
    if handoff is None:
        raise LookupError("Handoff not found")
    state = describe(session, handoff)
    if state["delivery"] != "succeeded":
        raise RecommendationConflict("Only a delivered task can be completed")
    if not handoff.completed_at:
        now = datetime.now(UTC)
        if handoff.due_at <= now:
            flag_overdue(session, handoff, now)
        handoff.completed_at = now
        audit(
            session,
            handoff.workflow_id,
            "handoff_task_completed",
            actor=ACTOR,
            reason=request.reason,
        )
    return describe(session, handoff)


def flag_overdue(session: Session, handoff: CRMHandoff, now: datetime):
    if not handoff.overdue_at:
        handoff.overdue_at = now
        audit(
            session,
            handoff.workflow_id,
            "handoff_task_overdue",
            proposal_id=handoff.proposal_id,
            due_at=handoff.due_at.isoformat(),
        )


def escalate_overdue(engine: Engine, now: datetime) -> int:
    with Session(engine) as session, session.begin():
        due = session.scalars(
            select(CRMHandoff)
            .join(WorkflowRun, WorkflowRun.id == CRMHandoff.workflow_id)
            .where(
                CRMHandoff.due_at <= now,
                CRMHandoff.completed_at.is_(None),
                CRMHandoff.overdue_at.is_(None),
                WorkflowRun.status == "completed",
            )
            .order_by(CRMHandoff.due_at, CRMHandoff.proposal_id)
            .limit(50)
            .with_for_update(of=CRMHandoff, skip_locked=True)
        ).all()
        for handoff in due:
            flag_overdue(session, handoff, now)
        return len(due)
