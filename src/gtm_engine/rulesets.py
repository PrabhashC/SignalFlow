"""Version labels are immutable for new registrations; historical snapshots stay intact."""

import hashlib

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from gtm_engine.domain.rules import RuleConfig
from gtm_engine.models import Ruleset


class RuleVersionConflict(Exception):
    pass


def register_rules(session: Session, rules: RuleConfig) -> None:
    key = int.from_bytes(
        hashlib.sha256(f"rules:{rules.version}".encode()).digest()[:8], signed=True
    )
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    existing = session.scalars(select(Ruleset.digest).where(Ruleset.version == rules.version)).all()
    if any(digest != rules.digest for digest in existing):
        raise RuleVersionConflict()
    session.execute(
        insert(Ruleset)
        .values(
            digest=rules.digest,
            version=rules.version,
            snapshot=rules.model_dump(mode="json"),
        )
        .on_conflict_do_nothing(index_elements=[Ruleset.digest])
    )
