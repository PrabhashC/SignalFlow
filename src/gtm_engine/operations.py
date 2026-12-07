"""Explicit, idempotent local operator recovery; no new external writes."""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from gtm_engine.mappings import save_mapping
from gtm_engine.models import (
    ActionOutbox,
    CRMMapping,
    MockReceipt,
    MockRecord,
    OperatorRequest,
    SourceEvent,
    WorkflowRun,
)
from gtm_engine.schemas import ReconcileRequest, RetryRequest
from gtm_engine.workflow import audit, payload_digest


class OperationError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status


def lock_run(session: Session, event_id: UUID) -> WorkflowRun:
    # Retry needs the inbox lock too; this ordering matches the event consumer.
    event = session.scalar(select(SourceEvent).where(SourceEvent.id == event_id).with_for_update())
    if event is None:
        raise OperationError("event_not_found", 404)
    return session.scalar(
        select(WorkflowRun)
        .where(WorkflowRun.id == event_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


def action_evidence(session: Session, action: ActionOutbox) -> tuple[str | None, str]:
    key = action.payload["entity_key"]
    receipt = session.get(MockReceipt, action.action_key)
    record = session.get(MockRecord, key)
    if receipt is None:
        if action.status == "succeeded":
            return None, "missing_receipt"
        return None, "no_receipt_yet"
    if record is None:
        return None, "missing_mock_record"
    expected = f"mock-{uuid5(NAMESPACE_URL, key)}"
    if receipt.external_id != record.external_id or record.external_id != expected:
        return None, "external_identity_mismatch"
    if record.kind != action.kind:
        return None, "external_kind_mismatch"
    other = session.scalar(
        select(CRMMapping).where(
            CRMMapping.external_id == receipt.external_id, CRMMapping.entity_key != key
        )
    )
    if other is not None:
        return None, "mapping_identity_conflict"
    return receipt.external_id, "verified_receipt"


def inspect_reconciliation(session: Session, event_id: UUID) -> dict:
    run = session.get(WorkflowRun, event_id)
    if run is None:
        raise OperationError("event_not_found", 404)
    items = []
    for action in session.scalars(
        select(ActionOutbox)
        .where(ActionOutbox.workflow_id == event_id)
        .order_by(ActionOutbox.position)
    ):
        external_id, evidence = action_evidence(session, action)
        mapping = session.get(CRMMapping, action.payload["entity_key"])
        kind, internal_id = action.payload["entity_key"].split(":", 1)
        mapping_ok = bool(
            mapping
            and mapping.external_id == external_id
            and mapping.entity_kind == kind
            and mapping.internal_id == UUID(internal_id)
            and mapping.provider == "mock"
            and mapping.verified_at is not None
        )
        items.append(
            {
                "action_id": str(action.id),
                "kind": action.kind,
                "status": action.status,
                "evidence": evidence,
                "mapping_consistent": mapping_ok,
                "acknowledgement_consistent": bool(
                    external_id
                    and action.status == "succeeded"
                    and action.external_id == external_id
                ),
            }
        )
    return {
        "event_id": str(event_id),
        "generation": run.generation,
        "evidence": "synthetic_mock_crm",
        "actions": items,
    }


def execute_operator_request(
    session: Session,
    event_id: UUID,
    key: str,
    operation: str,
    body: RetryRequest | ReconcileRequest,
) -> dict:
    if session.get(WorkflowRun, event_id) is None:
        raise OperationError("event_not_found", 404)
    digest = payload_digest(
        {"event_id": str(event_id), "operation": operation, "body": body.model_dump()}
    )
    # A unique request row serializes retries of the operator HTTP request itself.
    inserted = session.scalar(
        insert(OperatorRequest)
        .values(
            request_key=key,
            workflow_id=event_id,
            operation=operation,
            request_digest=digest,
            result={},
        )
        .on_conflict_do_nothing(index_elements=[OperatorRequest.request_key])
        .returning(OperatorRequest.request_key)
    )
    if inserted is None:
        previous = session.get(OperatorRequest, key)
        if previous.request_digest != digest:
            raise OperationError("operator_key_reused")
        return previous.result
    run = lock_run(session, event_id)
    if run.generation != body.expected_generation:
        raise OperationError("stale_generation")
    if operation == "retry":
        result = retry_failed(session, run, body)
    else:
        result = reconcile(session, run)
    row = session.get(OperatorRequest, key)
    row.result = result
    return result


def retry_failed(session: Session, run: WorkflowRun, body: RetryRequest) -> dict:
    if run.status != "failed":
        raise OperationError("only_failed_workflows_can_retry")
    event = session.get(SourceEvent, run.id)
    actions = session.scalars(
        select(ActionOutbox)
        .where(ActionOutbox.workflow_id == run.id)
        .order_by(ActionOutbox.position)
        .with_for_update()
    ).all()
    retry_actions = [action for action in actions if action.status in {"failed", "cancelled"}]
    if not retry_actions and event.status != "failed":
        raise OperationError("reconcile_instead_of_retry")
    for action in retry_actions:
        if body.clear_demo_failure and action.payload.get("demo_failure") in {
            "permanent",
            "transient_once",
        }:
            action.payload = action.payload | {"demo_failure": "none"}
        action.status, action.error_code = "pending", None
        action.attempts_in_cycle = 0
        action.next_attempt_at = datetime.now(UTC)
    if event.status == "failed":
        event.status, event.attempts_in_cycle = "pending", 0
        event.next_attempt_at = datetime.now(UTC)
        run.status = "pending"
    else:
        run.status = "awaiting_actions"
    run.generation += 1
    run.error_code, run.finished_at = None, None
    audit(
        session,
        run.id,
        "operator_retry",
        generation=run.generation,
        reset_actions=len(retry_actions),
        cleared_demo_failure=body.clear_demo_failure,
    )
    return {
        "event_id": str(run.id),
        "status": run.status,
        "generation": run.generation,
        "reset_actions": len(retry_actions),
    }


def reconcile(session: Session, run: WorkflowRun) -> dict:
    repaired, issues = 0, []
    actions = session.scalars(
        select(ActionOutbox)
        .where(ActionOutbox.workflow_id == run.id)
        .order_by(ActionOutbox.position)
        .with_for_update()
    ).all()
    for action in actions:
        external_id, evidence = action_evidence(session, action)
        if external_id:
            mapping = session.get(CRMMapping, action.payload["entity_key"])
            kind, internal_id = action.payload["entity_key"].split(":", 1)
            needs_repair = (
                action.status != "succeeded"
                or action.external_id != external_id
                or mapping is None
                or mapping.external_id != external_id
                or mapping.entity_kind != kind
                or mapping.internal_id != UUID(internal_id)
                or mapping.provider != "mock"
                or mapping.verified_at is None
            )
            if needs_repair:
                save_mapping(session, action.payload["entity_key"], external_id)
                action.status, action.external_id, action.error_code = (
                    "succeeded",
                    external_id,
                    None,
                )
                repaired += 1
                audit(
                    session,
                    run.id,
                    "action_reconciled",
                    action_id=str(action.id),
                    external_id=external_id,
                    evidence=evidence,
                )
        elif evidence != "no_receipt_yet":
            issues.append({"action_id": str(action.id), "code": evidence})
    if issues:
        run.status, run.error_code, run.finished_at = (
            "failed",
            "reconciliation_mismatch",
            datetime.now(UTC),
        )
    elif actions and all(action.status == "succeeded" for action in actions):
        run.status, run.error_code = "completed", None
        run.finished_at = run.finished_at or datetime.now(UTC)
    run.generation += 1
    audit(
        session,
        run.id,
        "reconciliation_checked",
        repaired=repaired,
        issues=issues,
        generation=run.generation,
    )
    return {
        "event_id": str(run.id),
        "generation": run.generation,
        "status": run.status,
        "repaired": repaired,
        "issues": issues,
    }
