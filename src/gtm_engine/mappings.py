from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from gtm_engine.models import CRMMapping


def save_mapping(session: Session, entity_key: str, external_id: str) -> None:
    kind, internal_id = entity_key.split(":", 1)
    session.execute(
        insert(CRMMapping)
        .values(
            entity_key=entity_key,
            provider="mock",
            external_id=external_id,
            entity_kind=kind,
            internal_id=UUID(internal_id),
            verified_at=datetime.now(UTC),
        )
        .on_conflict_do_update(
            index_elements=[CRMMapping.entity_key],
            set_={
                "provider": "mock",
                "external_id": external_id,
                "entity_kind": kind,
                "internal_id": UUID(internal_id),
                "verified_at": datetime.now(UTC),
            },
        )
    )
