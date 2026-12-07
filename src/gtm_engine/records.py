"""Read-only, explicitly projected records for the local operator UI."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gtm_engine.models import (
    ActionOutbox,
    AuditEntry,
    Contact,
    CRMMapping,
    MockReceipt,
    MockRecord,
    Organization,
    Ruleset,
    SourceEvent,
    WorkflowRun,
)


@dataclass(frozen=True)
class Resource:
    model: Any
    columns: tuple[str, ...]
    order: str
    description: str
    storage: str = "table"


RESOURCES = {
    "source_events": Resource(
        SourceEvent,
        (
            "id",
            "source",
            "external_event_id",
            "event_type",
            "status",
            "received_at",
            "attempts",
            "duplicate_count",
        ),
        "received_at",
        "Source identity and processing state; raw payload omitted.",
    ),
    "organizations": Resource(
        Organization,
        ("id", "name", "domain", "source_event_id"),
        "id",
        "Canonical companies from submitted evidence; domains are unverified.",
    ),
    "contacts": Resource(
        Contact,
        ("id", "organization_id", "source_event_id"),
        "id",
        "Canonical contacts; names and emails are redacted.",
    ),
    "qualifications": Resource(
        WorkflowRun,
        ("id", "decision", "reasons", "rules_version", "rules_digest"),
        "id",
        "Persisted decision fields on workflow_runs; no separate qualifications table.",
        "projection",
    ),
    "ownership_assignments": Resource(
        WorkflowRun,
        ("id", "owner", "rules_version", "organization_id"),
        "id",
        "Persisted owner fields on workflow_runs; no separate assignments table.",
        "projection",
    ),
    "workflow_runs": Resource(
        WorkflowRun,
        (
            "id",
            "status",
            "decision",
            "reasons",
            "rules_version",
            "rules_digest",
            "organization_id",
            "contact_id",
            "owner",
            "generation",
            "finished_at",
            "error_code",
        ),
        "id",
        "Durable workflow state.",
    ),
    "audit_entries": Resource(
        AuditEntry,
        ("id", "workflow_id", "step", "occurred_at"),
        "id",
        "Ordered persisted step metadata; use the trace for safe decision details.",
    ),
    "action_outbox": Resource(
        ActionOutbox,
        (
            "id",
            "workflow_id",
            "kind",
            "position",
            "status",
            "attempts",
            "attempts_in_cycle",
            "next_attempt_at",
            "error_code",
            "external_id",
        ),
        "id",
        "Durable CRM intents; payload omitted.",
    ),
    "crm_mappings": Resource(
        CRMMapping,
        ("entity_key", "provider", "entity_kind", "internal_id", "external_id", "verified_at"),
        "entity_key",
        "Links between canonical identities and mock CRM entities.",
    ),
    "mock_crm_records": Resource(
        MockRecord,
        ("entity_key", "external_id", "kind"),
        "entity_key",
        "Actual local mock CRM objects, with redacted field projections.",
    ),
    "mock_crm_receipts": Resource(
        MockReceipt,
        ("action_key", "external_id"),
        "action_key",
        "Actual idempotent receipts committed by the mock CRM.",
    ),
    "rulesets": Resource(
        Ruleset,
        ("digest", "version", "registered_at"),
        "digest",
        "Registered rule metadata; no arbitrary configuration values.",
    ),
}
UNIMPLEMENTED = {
    "signals": "No signal discovery model is implemented.",
    "opportunities": "No sales opportunity/deal model is implemented.",
}


def catalog() -> dict:
    return {
        "evidence": "synthetic_demo",
        "resources": [
            {
                "resource": name,
                "storage": resource.storage,
                "table": resource.model.__tablename__,
                "description": resource.description,
            }
            for name, resource in RESOURCES.items()
        ]
        + [
            {
                "resource": name,
                "storage": "not_implemented",
                "table": None,
                "description": description,
            }
            for name, description in UNIMPLEMENTED.items()
        ],
    }


def records(session: Session, name: str, limit: int, offset: int, event_id: UUID | None) -> dict:
    if name not in RESOURCES and name not in UNIMPLEMENTED:
        raise HTTPException(status_code=404, detail="Unknown record resource")
    if name in UNIMPLEMENTED:
        return {
            "resource": name,
            "storage": "not_implemented",
            "description": UNIMPLEMENTED[name],
            "items": [],
            "total": 0,
            "limit": limit,
            "offset": offset,
            "has_more": False,
        }
    resource = RESOURCES[name]
    model = resource.model
    conditions = []
    if name == "qualifications":
        conditions.append(WorkflowRun.decision.is_not(None))
    if name == "ownership_assignments":
        conditions.append(WorkflowRun.owner.is_not(None))
    if event_id is not None:
        run = session.get(WorkflowRun, event_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Event not found")
        keys = [
            f"organization:{run.organization_id}",
            f"contact:{run.contact_id}",
            f"followup:{run.id}",
        ]
        if model in (SourceEvent, WorkflowRun):
            conditions.append(model.id == event_id)
        elif model is Organization:
            conditions.append(model.id == run.organization_id)
        elif model is Contact:
            conditions.append(model.id == run.contact_id)
        elif model in (AuditEntry, ActionOutbox):
            conditions.append(model.workflow_id == event_id)
        elif model in (CRMMapping, MockRecord):
            conditions.append(model.entity_key.in_(keys))
        elif model is MockReceipt:
            conditions.append(
                model.action_key.in_(
                    select(ActionOutbox.action_key).where(ActionOutbox.workflow_id == event_id)
                )
            )
        elif model is Ruleset:
            conditions.append(model.digest == run.rules_digest)
    total = session.scalar(select(func.count()).select_from(model).where(*conditions))
    ordering = [getattr(model, resource.order)]
    if resource.order != "id" and hasattr(model, "id"):
        ordering.append(model.id)
    rows = session.scalars(
        select(model).where(*conditions).order_by(*ordering).offset(offset).limit(limit)
    ).all()
    items = []
    for row in rows:
        item = {column: getattr(row, column) for column in resource.columns}
        if model is Contact:
            item["name_present"] = bool(row.name)
            item["email"] = "[redacted]" if row.email else None
        if model is MockRecord:
            # Never forward arbitrary JSON, even if a legacy payload contains a secret.
            safe = {
                key: row.payload[key]
                for key in (
                    "entity_key",
                    "organization_key",
                    "contact_key",
                    "owner",
                    "domain",
                    "name",
                )
                if key in row.payload
            }
            if "email" in row.payload:
                safe["email"] = "[redacted]"
            item["fields"] = safe
            mapping = session.get(CRMMapping, row.entity_key)
            item["mapped_internal_id"] = mapping.internal_id if mapping else None
            item["mapped_entity_kind"] = mapping.entity_kind if mapping else None
            item["mapping_matches"] = bool(mapping and mapping.external_id == row.external_id)
        items.append(item)
    return {
        "resource": name,
        "storage": resource.storage,
        "description": resource.description,
        "evidence": "synthetic_demo",
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }
