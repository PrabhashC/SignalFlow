"""Evidence-bound, local recommendation review. No delivery side effects."""

from copy import deepcopy
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from gtm_engine.models import ActionProposal, ProposalDisposition, ReviewDecision
from gtm_engine.prioritization.data import digest_json
from gtm_engine.prioritization.profile import TIMING, profile
from gtm_engine.prioritization.workbench import ACTOR, active_decisions, decision_rows, lock_scope
from gtm_engine.schemas import Contract, Text

VERSION = "deterministic-nba-v1"
Action = Literal[
    "qualification_review",
    "prepare_follow_up_task",
    "nurture_review",
    "request_missing_information",
]
Instructions = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]


class RecommendationConflict(ValueError):
    pass


class Payload(Contract):
    action: Action
    title: Text
    instructions: Instructions
    evidence_refs: list[Text] = Field(min_length=1, max_length=8)


class Draft(Contract):
    payload: Payload
    rationale: Text
    uncertainty: Text
    missing_information: list[Text] = Field(max_length=40)


class ProposalRequest(Contract):
    review_id: int = Field(gt=0)
    snapshot_id: Text
    reconsider_reason: Text | None = None


class DispositionRequest(Contract):
    decision: Literal["approve", "edit", "defer", "reject"]
    reason: Text
    revision: int = Field(ge=1)
    payload_digest: Text
    edited_payload: Payload | None = None


def evidence_index(snapshot):
    cutoff = datetime.fromisoformat(snapshot["cutoff_at"])
    records = [snapshot.get(name) for name in ("lead", "account", "contact")]
    records.extend(item for events in snapshot["engagement"].values() for item in events)
    return {
        item["reference"]: item
        for item in records
        if item
        and datetime.fromisoformat(item["source_at"])
        <= datetime.fromisoformat(item["available_at"])
        <= cutoff
    }


def validate_evidence(payload: Payload, snapshot):
    refs = payload.evidence_refs
    evidence = evidence_index(snapshot)
    if len(set(refs)) != len(refs) or not set(refs) <= evidence.keys():
        raise RecommendationConflict("Evidence must reference records available in this snapshot")
    if payload.action == "prepare_follow_up_task" and not any(
        item["source"] in {"tables/touches.parquet", "tables/sessions.parquet"}
        for key, item in evidence.items()
        if key in refs
    ):
        raise RecommendationConflict(
            "Follow-up preparation requires recorded touch or website evidence"
        )


def deterministic(snapshot) -> Draft:
    evidence = evidence_index(snapshot)
    engagement = sorted(
        (
            item
            for item in evidence.values()
            if item["source"] in {"tables/touches.parquet", "tables/sessions.parquet"}
        ),
        key=lambda item: (item["available_at"], item["reference"]),
        reverse=True,
    )
    if engagement and snapshot.get("contact") and snapshot.get("account"):
        payload = Payload(
            action="prepare_follow_up_task",
            title="Prepare a follow-up review task",
            instructions="Review the engagement and confirm the contact and reason for follow-up.",
            evidence_refs=[item["reference"] for item in engagement[:2]],
        )
        rationale = "The lead has a linked account and contact plus recorded engagement."
    else:
        lead_ref = snapshot.get("lead", {}).get("reference")
        if lead_ref not in evidence:
            raise RecommendationConflict("A verified lead record is required to propose an action")
        payload = Payload(
            action="request_missing_information",
            title="Review missing lead information",
            instructions="Confirm the account, contact details, and engagement before follow-up.",
            evidence_refs=[lead_ref],
        )
        rationale = (
            "The snapshot lacks sufficient linked identity and engagement evidence for follow-up."
        )
    return Draft(
        payload=payload,
        rationale=rationale,
        uncertainty="Buying intent and contact details remain unverified in this simulation.",
        missing_information=snapshot["missing_fields"][:40],
    )


def recommend(snapshot, provider=None) -> tuple[Draft, str]:
    if provider is not None:
        try:
            candidate = Draft.model_validate(provider(deepcopy(snapshot)))
            validate_evidence(candidate.payload, snapshot)
            # An alternate draft cannot omit known gaps or introduce unverified claims.
            grounded = deterministic(snapshot)
            if candidate != grounded:
                raise RecommendationConflict(
                    "Provider draft differs from the grounded recommendation"
                )
            return candidate, "validated provider"
        except (OSError, ValidationError, RecommendationConflict):
            source = "deterministic fallback"
    else:
        source = "deterministic"
    draft = deterministic(snapshot)
    validate_evidence(draft.payload, snapshot)
    return draft, source


def selected_snapshot(session, review_id):
    review = session.get(ReviewDecision, review_id)
    if review is None:
        raise LookupError("Selected lead review not found")
    lock_scope(session, review.scope)
    if review_id not in active_decisions(decision_rows(session, review.scope)):
        raise RecommendationConflict("The review selection is no longer active")
    snapshot = profile(TIMING, review.lead_id, review.policy["day"])
    if snapshot.get("snapshot_id") != review.snapshot_id:
        raise RecommendationConflict("The saved review snapshot is no longer current")
    return review, snapshot


def context_key(review):
    return digest_json([review.scope, review.lead_id, review.snapshot_id, VERSION])


def describe(session, row):
    events = session.scalars(
        select(ProposalDisposition)
        .where(ProposalDisposition.proposal_id == row.id)
        .order_by(ProposalDisposition.id)
    )
    return {
        "id": row.id,
        "review_id": row.review_id,
        "snapshot_id": row.snapshot_id,
        "version": row.version,
        "original": row.original,
        "payload": row.payload,
        "payload_digest": digest_json(row.payload),
        "revision": row.revision,
        "status": row.status,
        "created_at": row.created_at,
        "history": [
            {
                key: getattr(event, key)
                for key in ("actor", "decision", "reason", "revision", "payload", "created_at")
            }
            for event in events
        ],
    }


def history(session: Session, review_id: int):
    review = session.get(ReviewDecision, review_id)
    if review is None:
        raise LookupError("Review not found")
    rows = session.scalars(
        select(ActionProposal)
        .where(ActionProposal.context_key == context_key(review))
        .order_by(ActionProposal.id.desc())
    ).all()
    return {"proposals": [describe(session, row) for row in rows]}


def create(session: Session, request: ProposalRequest):
    review, snapshot = selected_snapshot(session, request.review_id)
    if request.snapshot_id != snapshot["snapshot_id"]:
        raise RecommendationConflict("Refresh the selected snapshot before requesting a proposal")
    context = context_key(review)
    previous = session.scalar(
        select(ActionProposal)
        .where(ActionProposal.context_key == context)
        .order_by(ActionProposal.id.desc())
        .limit(1)
    )
    if previous:
        if previous.status in {"pending", "approved"} and previous.review_id == review.id:
            return describe(session, previous)
        if previous.status in {"deferred", "rejected"} and request.reconsider_reason is None:
            raise RecommendationConflict(
                "An unchanged dismissed proposal requires explicit reconsideration"
            )
    draft, source = recommend(snapshot)
    row = ActionProposal(
        review_id=review.id,
        context_key=context,
        snapshot_id=review.snapshot_id,
        version=VERSION,
        original={
            **draft.model_dump(mode="json"),
            "source": source,
            "reconsider_reason": request.reconsider_reason,
        },
        payload=draft.payload.model_dump(mode="json"),
    )
    session.add(row)
    session.flush()
    return describe(session, row)


def dispose(session: Session, proposal_id: int, request: DispositionRequest):
    row = session.get(ActionProposal, proposal_id)
    if row is None:
        raise LookupError("Proposal not found")
    _, snapshot = selected_snapshot(session, row.review_id)
    session.refresh(row)
    if (
        row.status != "pending"
        or row.revision != request.revision
        or digest_json(row.payload) != request.payload_digest
    ):
        raise RecommendationConflict("Proposal or payload revision is stale")
    if (request.decision == "edit") != (request.edited_payload is not None):
        raise RecommendationConflict("Only an edit can include a revised payload")
    payload = request.edited_payload or Payload.model_validate(row.payload)
    validate_evidence(payload, snapshot)
    row.payload = payload.model_dump(mode="json")
    if request.decision == "edit":
        row.revision += 1
    else:
        row.status = {"approve": "approved", "defer": "deferred", "reject": "rejected"}[
            request.decision
        ]
    session.add(
        ProposalDisposition(
            proposal_id=row.id,
            actor=ACTOR,
            decision=request.decision,
            reason=request.reason,
            revision=row.revision,
            payload=row.payload,
        )
    )
    session.flush()
    return describe(session, row)
