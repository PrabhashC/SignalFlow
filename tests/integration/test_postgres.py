"""Runs only against an explicitly supplied, disposable database."""

from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from gtm_engine.main import create_app
from gtm_engine.models import SourceEvent


@pytest.mark.postgres
def test_clean_migration_constraints_and_readiness(database):
    settings, engine = database
    # Refuse to run this migration round trip against a populated schema.
    assert inspect(engine).get_table_names() == [], "Test database must be empty"
    config = Config("alembic.ini")
    try:
        command.upgrade(config, "head")
        command.check(config)
        with TestClient(create_app(settings)) as client:
            assert client.get("/ready").status_code == 200
        with Session(engine) as session:
            session.add(
                SourceEvent(
                    source="demo",
                    external_event_id="one",
                    event_type="lead_received",
                    raw_payload={"synthetic": True},
                )
            )
            session.commit()
            event = session.query(SourceEvent).one()
            assert event.status == "pending"
            assert event.received_at.tzinfo is not None
            session.add(
                SourceEvent(
                    source="demo",
                    external_event_id="one",
                    event_type="lead_received",
                    raw_payload={},
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
            with pytest.raises(IntegrityError):
                session.execute(
                    text(
                        "INSERT INTO source_events (id, source, external_event_id, event_type, "
                        "raw_payload, status) VALUES "
                        "(:id, 'demo', 'two', 'lead_received', '{}', 'bad')"
                    ),
                    {"id": uuid4()},
                )
                session.commit()
            session.rollback()
        command.downgrade(config, "base")
        assert "source_events" not in inspect(engine).get_table_names()
        command.upgrade(config, "head")
    finally:
        engine.dispose()


@pytest.mark.postgres
def test_m1_upgrade_preserves_records_and_backfills_history(database):
    import json

    from gtm_engine.domain.rules import load_rules
    from gtm_engine.models import CRMMapping, Ruleset, WorkflowRun

    _, engine = database
    config = Config("alembic.ini")
    command.upgrade(config, "0002_workflow")
    event_id = uuid4()
    rules = load_rules("config/demo_rules.toml")
    with engine.begin() as connection:
        connection.execute(
            text("""INSERT INTO source_events
            (id, source, external_event_id, event_type, raw_payload, status, attempts)
            VALUES (:id, 'legacy_demo', 'one', 'lead_received', '{}', 'completed', 2)"""),
            {"id": event_id},
        )
        connection.execute(
            text("""INSERT INTO workflow_runs
            (id, status, decision, reasons, rules_version, rules_digest, rules_snapshot)
            VALUES (:id, 'completed', 'qualified', '[]', :version, :digest,
                    CAST(:snapshot AS jsonb))"""),
            {
                "id": event_id,
                "version": rules.version,
                "digest": rules.digest,
                "snapshot": json.dumps(rules.model_dump(mode="json")),
            },
        )
        connection.execute(
            text("""INSERT INTO crm_mappings (entity_key, external_id)
            VALUES (:key, 'mock-legacy-id')"""),
            {"key": f"followup:{event_id}"},
        )
    command.upgrade(config, "head")
    command.check(config)
    with Session(engine) as session:
        event = session.get(SourceEvent, event_id)
        assert event.attempts == event.attempts_in_cycle == 2
        assert event.duplicate_count == 0
        run = session.get(WorkflowRun, event_id)
        assert run.status == "completed" and run.generation == 0
        assert session.get(Ruleset, rules.digest).snapshot == run.rules_snapshot
        mapping = session.get(CRMMapping, f"followup:{event_id}")
        assert mapping.entity_kind == "followup" and mapping.internal_id == event_id
        assert mapping.verified_at is None  # Backfill is not proof of external verification.
