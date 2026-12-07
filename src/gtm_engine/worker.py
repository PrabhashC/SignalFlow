"""Durable polling worker: python -m gtm_engine.worker."""

import logging
import signal
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import Engine, exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from gtm_engine.config import Settings
from gtm_engine.connectors.crm_base import CRMClient, PermanentCRMError, TransientCRMError
from gtm_engine.connectors.crm_mock import MockCRM
from gtm_engine.db import build_engine
from gtm_engine.domain.rules import RuleConfig, load_rules
from gtm_engine.mappings import save_mapping
from gtm_engine.models import ActionOutbox, SourceEvent, WorkerState, WorkflowRun
from gtm_engine.prioritization.handoffs import escalate_overdue
from gtm_engine.workflow import audit, plan

logger = logging.getLogger("gtm_engine.worker")


def retry_delay(attempt: int, base: float) -> float:
    return min(base * 2 ** (attempt - 1), 60.0)


def process_event(engine: Engine, settings: Settings, rules: RuleConfig) -> bool:
    with Session(engine) as session, session.begin():
        event = session.scalar(
            select(SourceEvent)
            .where(
                SourceEvent.status == "pending",
                SourceEvent.next_attempt_at <= datetime.now(UTC),
            )
            .order_by(SourceEvent.received_at, SourceEvent.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if event is None:
            return False
        event.attempts += 1
        event.attempts_in_cycle += 1
        try:
            # An error rolls back canonical objects and action creation as a unit.
            with session.begin_nested():
                plan(session, event, rules)
                session.flush()
        except Exception as exc:
            permanent = isinstance(exc, (ValidationError, ValueError))
            terminal = permanent or event.attempts_in_cycle >= settings.max_attempts
            event.status = "failed" if terminal else "pending"
            event.next_attempt_at = datetime.now(UTC) + timedelta(
                seconds=retry_delay(event.attempts_in_cycle, settings.retry_base_seconds)
            )
            run = session.get(WorkflowRun, event.id)
            run.error_code = "invalid_event" if permanent else "processing_error"
            if terminal:
                run.status, run.finished_at = "failed", datetime.now(UTC)
            audit(
                session,
                event.id,
                "processing_failed" if terminal else "processing_retry",
                error_code=run.error_code,
                attempt=event.attempts,
            )
    return True


def process_action(engine: Engine, settings: Settings, crm: CRMClient) -> bool:
    with Session(engine) as session, session.begin():
        previous = aliased(ActionOutbox)
        blocked = exists(
            select(previous.id).where(
                previous.workflow_id == ActionOutbox.workflow_id,
                previous.position < ActionOutbox.position,
                previous.status != "succeeded",
            )
        )
        # All action consumers and operator mutations lock workflow -> actions.
        # This also serializes dependent actions without blocking unrelated workflows.
        eligible = exists(
            select(ActionOutbox.id).where(
                ActionOutbox.workflow_id == WorkflowRun.id,
                ActionOutbox.status.in_(["pending", "retry"]),
                ActionOutbox.next_attempt_at <= datetime.now(UTC),
                ~blocked,
            )
        )
        run = session.scalar(
            select(WorkflowRun)
            .where(
                WorkflowRun.status == "awaiting_actions",
                eligible,
            )
            .order_by(WorkflowRun.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if run is None:
            return False
        action = session.scalar(
            select(ActionOutbox)
            .where(
                ActionOutbox.workflow_id == run.id,
                ActionOutbox.status.in_(["pending", "retry"]),
                ActionOutbox.next_attempt_at <= datetime.now(UTC),
                ~blocked,
            )
            .order_by(ActionOutbox.next_attempt_at, ActionOutbox.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if action is None:
            return False
        action.attempts += 1
        action.attempts_in_cycle += 1
        try:
            external_id = crm.execute(action.action_key, action.kind, action.payload)
        except (TransientCRMError, PermanentCRMError) as exc:
            terminal = (
                isinstance(exc, PermanentCRMError)
                or action.attempts_in_cycle >= settings.max_attempts
            )
            action.status = "failed" if terminal else "retry"
            action.error_code = (
                "crm_permanent" if isinstance(exc, PermanentCRMError) else "crm_transient"
            )
            action.next_attempt_at = datetime.now(UTC) + timedelta(
                seconds=retry_delay(action.attempts_in_cycle, settings.retry_base_seconds)
            )
            audit(
                session,
                action.workflow_id,
                "action_failed" if terminal else "action_retry",
                kind=action.kind,
                error_code=action.error_code,
                attempt=action.attempts,
            )
            if terminal:
                run = session.get(WorkflowRun, action.workflow_id)
                run.status, run.error_code, run.finished_at = (
                    "failed",
                    action.error_code,
                    datetime.now(UTC),
                )
                for remaining in session.scalars(
                    select(ActionOutbox).where(
                        ActionOutbox.workflow_id == action.workflow_id,
                        ActionOutbox.position > action.position,
                        ActionOutbox.status.in_(["pending", "retry"]),
                    )
                ):
                    remaining.status, remaining.error_code = "cancelled", "dependency_failed"
        else:
            action.status, action.external_id, action.error_code = "succeeded", external_id, None
            save_mapping(session, action.payload["entity_key"], external_id)
            audit(
                session,
                action.workflow_id,
                "action_succeeded",
                kind=action.kind,
                external_id=external_id,
                attempt=action.attempts,
            )
            session.flush()
            unfinished = session.scalar(
                select(ActionOutbox.id)
                .where(
                    ActionOutbox.workflow_id == action.workflow_id,
                    ActionOutbox.status != "succeeded",
                )
                .limit(1)
            )
            if unfinished is None:
                run = session.get(WorkflowRun, action.workflow_id)
                run.status, run.finished_at = "completed", datetime.now(UTC)
                audit(session, action.workflow_id, "completed")
    return True


def heartbeat(engine: Engine, worker_id, rules_digest: str, error_code: str | None = None):
    with Session(engine) as session, session.begin():
        values = {
            "worker_id": worker_id,
            "seen_at": datetime.now(UTC),
            "rules_digest": rules_digest,
            "error_code": error_code,
        }
        session.execute(
            insert(WorkerState)
            .values(**values)
            .on_conflict_do_update(index_elements=[WorkerState.worker_id], set_=values)
        )


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings()
    rules = load_rules(settings.rules_path)
    engine = build_engine(settings)
    crm = MockCRM(engine)
    stop = threading.Event()
    worker_id = uuid4()
    next_heartbeat = 0.0
    last_error = None
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    try:
        while not stop.is_set():
            if time.monotonic() >= next_heartbeat:
                try:
                    heartbeat(engine, worker_id, rules.digest, last_error)
                    escalate_overdue(engine, datetime.now(UTC))
                    next_heartbeat = time.monotonic() + settings.worker_heartbeat_seconds
                except Exception:
                    logger.error('{"event":"heartbeat_failed","error_code":"database_error"}')
                    stop.wait(settings.worker_poll_seconds)
                    continue
            try:
                event_work = process_event(engine, settings, rules)
                action_work = process_action(engine, settings, crm)
                last_error = None
                if not event_work and not action_work:
                    stop.wait(settings.worker_poll_seconds)
            except Exception:
                last_error = "worker_error"
                next_heartbeat = 0.0
                # Crashed transaction is rolled back; queued work remains claimable.
                logger.error('{"event":"worker_iteration_failed","error_code":"worker_error"}')
                stop.wait(settings.worker_poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
