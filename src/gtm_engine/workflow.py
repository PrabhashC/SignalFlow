"""Transactional event planning, separate from HTTP routes and CRM side effects."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from gtm_engine.domain.identity import resolve
from gtm_engine.domain.rules import RuleConfig, normalize, qualify, route
from gtm_engine.models import ActionOutbox, AuditEntry, SourceEvent, WorkflowRun
from gtm_engine.rulesets import register_rules
from gtm_engine.schemas import LeadEvent


class EventConflict(Exception):
    pass


def audit(session: Session, workflow_id, step: str, **detail):
    # Call sites pass explicit codes/IDs only, never source bodies or exception strings.
    session.add(AuditEntry(workflow_id=workflow_id, step=step, detail=detail))


def payload_digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def ingest(session: Session, event: LeadEvent, rules: RuleConfig):
    payload = event.model_dump(mode="json")
    event_id = session.scalar(
        insert(SourceEvent)
        .values(
            id=uuid4(),
            source=event.source,
            external_event_id=event.external_event_id,
            event_type="lead_received",
            raw_payload=payload,
        )
        .on_conflict_do_nothing(constraint="uq_source_event_identity")
        .returning(SourceEvent.id)
    )
    if event_id is None:
        existing = session.scalar(
            select(SourceEvent).where(
                SourceEvent.source == event.source,
                SourceEvent.external_event_id == event.external_event_id,
            )
        )
        if payload_digest(existing.raw_payload) != payload_digest(payload):
            raise EventConflict()
        existing.duplicate_count += 1
        return existing.id, False
    register_rules(session, rules)
    session.add(
        WorkflowRun(
            id=event_id,
            rules_version=rules.version,
            rules_digest=rules.digest,
            rules_snapshot=rules.model_dump(mode="json"),
        )
    )
    session.flush()
    audit(session, event_id, "accepted", evidence="synthetic_submission")
    return event_id, True


def plan(session: Session, event: SourceEvent, rules: RuleConfig):
    lead_event = LeadEvent.model_validate(event.raw_payload)
    lead = normalize(lead_event)
    run = session.get(WorkflowRun, event.id)
    run.error_code = None
    if run.rules_snapshot is not None:
        rules = RuleConfig.model_validate(run.rules_snapshot)
        if rules.digest != run.rules_digest:
            raise ValueError("rule_snapshot_digest_mismatch")
    else:
        register_rules(session, rules)
    org, person, issues = resolve(session, lead, event.id)
    audit(
        session,
        event.id,
        "normalized",
        organization_id=str(org.id) if org else None,
        contact_id=str(person.id) if person else None,
        identity_issues=issues,
    )
    decision, reasons = qualify(lead, rules, issues)
    run.organization_id = org.id if org else None
    run.contact_id = person.id if person else None
    run.rules_version, run.rules_digest = rules.version, rules.digest
    run.rules_snapshot = rules.model_dump(mode="json")
    if decision == "qualified":
        run.owner = route(lead.domain, rules)
        if run.owner is None:
            decision, reasons = "needs_review", ["no_eligible_owner"]
    run.decision, run.reasons = decision, reasons
    audit(
        session,
        event.id,
        "qualified",
        decision=decision,
        reasons=reasons,
        rules_version=rules.version,
        rules_digest=rules.digest,
    )
    if decision == "qualified":
        audit(session, event.id, "owner_assigned", owner=run.owner, reason="stable_domain_hash")
        actions = [
            (
                "upsert_company",
                {"entity_key": f"organization:{org.id}", "name": lead.name, "domain": lead.domain},
            ),
            (
                "upsert_contact",
                {
                    "entity_key": f"contact:{person.id}",
                    "email": lead.email,
                    "organization_key": f"organization:{org.id}",
                },
            ),
            (
                "create_followup_task",
                {
                    "entity_key": f"followup:{event.id}",
                    "owner": run.owner,
                    "contact_key": f"contact:{person.id}",
                    "demo_failure": lead_event.demo_failure,
                },
            ),
        ]
        for position, (kind, payload) in enumerate(actions):
            session.add(
                ActionOutbox(
                    workflow_id=event.id,
                    action_key=f"{event.id}:{kind}",
                    kind=kind,
                    payload=payload,
                    position=position,
                )
            )
        run.status = "awaiting_actions"
        audit(session, event.id, "actions_planned", count=len(actions))
    else:
        run.status = decision
        run.finished_at = datetime.now(UTC)
        audit(session, event.id, "review_queued" if decision == "needs_review" else "rejected")
    event.status = "completed"
