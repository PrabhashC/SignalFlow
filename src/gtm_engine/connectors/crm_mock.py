from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from gtm_engine.connectors.crm_base import PermanentCRMError, TransientCRMError
from gtm_engine.models import MockAttempt, MockReceipt, MockRecord


class MockCRM:
    """Independent commits simulate the external-action/local-acknowledgement gap."""

    def __init__(self, engine: Engine):
        self.engine = engine

    def execute(self, action_key: str, kind: str, payload: dict) -> str:
        failure = None
        external_id = ""
        with Session(self.engine) as session, session.begin():
            # INSERT/UPDATE serializes concurrent calls with the same idempotency key.
            attempt = session.scalar(
                insert(MockAttempt)
                .values(
                    action_key=action_key,
                    attempts=1,
                )
                .on_conflict_do_update(
                    index_elements=[MockAttempt.action_key],
                    set_={"attempts": MockAttempt.attempts + 1},
                )
                .returning(MockAttempt.attempts)
            )
            receipt = session.get(MockReceipt, action_key)
            if receipt:
                return receipt.external_id
            fault = payload.get("demo_failure", "none")
            if fault == "permanent":
                failure = PermanentCRMError("mock_validation_failed")
            elif fault == "transient_once" and attempt == 1:
                failure = TransientCRMError("mock_temporarily_unavailable")
            elif kind not in {"upsert_company", "upsert_contact", "create_followup_task"}:
                failure = PermanentCRMError("unsupported_action")
            else:
                entity_key = payload["entity_key"]
                external_id = f"mock-{uuid5(NAMESPACE_URL, entity_key)}"
                session.execute(
                    insert(MockRecord)
                    .values(
                        entity_key=entity_key,
                        external_id=external_id,
                        kind=kind,
                        payload=payload,
                    )
                    .on_conflict_do_nothing(index_elements=[MockRecord.entity_key])
                )
                # Existing canonical records remain stable; avoid stale concurrent overwrites.
                external_id = session.scalar(
                    select(MockRecord.external_id).where(MockRecord.entity_key == entity_key)
                )
                session.add(MockReceipt(action_key=action_key, external_id=external_id))
        if failure:
            raise failure
        return external_id
