import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from gtm_engine.connectors.crm_mock import MockCRM
from gtm_engine.domain.rules import load_rules
from gtm_engine.main import create_app
from gtm_engine.models import (
    ActionOutbox,
    AuditEntry,
    CRMMapping,
    MockAttempt,
    MockReceipt,
    MockRecord,
    OperatorRequest,
    Ruleset,
    SourceEvent,
    WorkerState,
    WorkflowRun,
)
from gtm_engine.worker import heartbeat, process_action, process_event

pytestmark = pytest.mark.postgres
HEADERS = {"X-API-Key": "local-demo-only"}
RULES = load_rules("config/demo_rules.toml")


def payload():
    return json.loads(Path("fixtures/demo_lead_events.json").read_text())[0]


def submit(client, body=None):
    response = client.post("/v1/events/lead-received", json=body or payload(), headers=HEADERS)
    assert response.status_code == 202, response.text
    return response.json()["event_id"]


def drain(engine, settings):
    crm = MockCRM(engine)
    for _ in range(40):
        event = process_event(engine, settings, RULES)
        action = process_action(engine, settings, crm)
        if not event and not action:
            break


def operate(client, event_id, kind, generation=0, key=None, **extra):
    return client.post(
        f"/v1/events/{event_id}/{kind}",
        json={"expected_generation": generation, **extra},
        headers={**HEADERS, "Idempotency-Key": key or str(uuid4())},
    )


def test_operator_retry_keeps_keys_attempts_and_original_payload(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event_id = submit(client, payload() | {"demo_failure": "permanent"})
        drain(engine, settings)
        with Session(engine) as session:
            keys_before = session.scalars(select(ActionOutbox.action_key)).all()
        assert (
            operate(client, event_id, "retry", key="recover", clear_demo_failure=True).status_code
            == 200
        )
        repeated = operate(client, event_id, "retry", key="recover", clear_demo_failure=True)
        assert repeated.status_code == 200
        assert repeated.json()["generation"] == 1
        assert (
            operate(client, event_id, "retry", key="recover", clear_demo_failure=False).status_code
            == 409
        )
        assert operate(client, event_id, "retry", generation=0).status_code == 409
        drain(engine, settings)
        trace = client.get(f"/v1/events/{event_id}/trace", headers=HEADERS).json()
        assert trace["status"] == "completed"
        assert trace["actions"][-1]["attempts"] == 2
        assert trace["actions"][-1]["attempts_in_cycle"] == 1
        with Session(engine) as session:
            assert session.scalars(select(ActionOutbox.action_key)).all() == keys_before
            assert (
                session.get(SourceEvent, UUID(event_id)).raw_payload["demo_failure"] == "permanent"
            )
            assert session.scalar(select(func.count()).select_from(MockRecord)) == 3
            assert session.scalar(select(func.count()).select_from(OperatorRequest)) == 1
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(AuditEntry)
                    .where(AuditEntry.step == "operator_retry")
                )
                == 1
            )


def test_concurrent_operator_requests_and_workers(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event_id = submit(client, payload() | {"demo_failure": "permanent"})
        drain(engine, settings)
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(
                pool.map(
                    lambda _: operate(
                        client, event_id, "retry", key="same-key", clear_demo_failure=True
                    ),
                    range(8),
                )
            )
        assert {r.status_code for r in responses} == {200}
        assert {r.json()["generation"] for r in responses} == {1}
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(drain, engine, settings) for _ in range(2)]
            futures += [
                pool.submit(operate, client, event_id, "reconcile", 1, f"reconcile-{i}")
                for i in range(2)
            ]
            results = [future.result() for future in futures]
        assert {r.status_code for r in results[2:]} == {200, 409}
        drain(engine, settings)
        assert (
            client.get(f"/v1/events/{event_id}/trace", headers=HEADERS).json()["status"]
            == "completed"
        )
        assert client.get("/v1/metrics", headers=HEADERS).json()["mock_records"] == 3


def test_reconcile_crash_receipt_and_missing_mapping_without_external_write(engine, database):
    settings, _ = database
    crm = MockCRM(engine)

    class Crash:
        def execute(self, *args):
            crm.execute(*args)
            raise RuntimeError("crash after external commit")

    with TestClient(create_app(settings)) as client:
        event_id = submit(client)
        process_event(engine, settings, RULES)
        with pytest.raises(RuntimeError):
            process_action(engine, settings, Crash())
        with Session(engine) as session:
            external_attempts = session.scalar(select(func.sum(MockAttempt.attempts)))
        response = operate(client, event_id, "reconcile", key="receipt-repair")
        assert response.status_code == 200, response.text
        assert response.json()["repaired"] == 1
        assert (
            operate(client, event_id, "reconcile", key="receipt-repair").json() == response.json()
        )
        with Session(engine) as session:
            assert session.scalar(select(func.sum(MockAttempt.attempts))) == external_attempts
        drain(engine, settings)
        with Session(engine) as session, session.begin():
            session.execute(delete(CRMMapping))
        report = client.get(f"/v1/events/{event_id}/reconciliation", headers=HEADERS).json()
        assert not any(a["mapping_consistent"] for a in report["actions"])
        repair = operate(client, event_id, "reconcile", generation=1)
        assert repair.json()["repaired"] == 3
        assert repair.json()["status"] == "completed"
        with Session(engine) as session:
            mappings = session.scalars(select(CRMMapping)).all()
            assert len(mappings) == 3
            assert {m.entity_kind for m in mappings} == {"organization", "contact", "followup"}
            assert all(m.internal_id and m.verified_at for m in mappings)


@pytest.mark.parametrize("corruption", ["missing_record", "receipt_mismatch", "missing_receipt"])
def test_reconcile_surfaces_disagreement_instead_of_recreating_crm(engine, database, corruption):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event_id = submit(client)
        drain(engine, settings)
        with Session(engine) as session, session.begin():
            action = session.scalar(select(ActionOutbox).order_by(ActionOutbox.position).limit(1))
            if corruption == "missing_record":
                session.execute(
                    delete(MockRecord).where(MockRecord.entity_key == action.payload["entity_key"])
                )
            elif corruption == "receipt_mismatch":
                session.get(MockReceipt, action.action_key).external_id = "mock-wrong-identity"
            else:
                session.execute(
                    delete(MockReceipt).where(MockReceipt.action_key == action.action_key)
                )
            attempts = session.scalar(select(func.sum(MockAttempt.attempts)))
        response = operate(client, event_id, "reconcile")
        assert response.json()["status"] == "failed"
        assert len(response.json()["issues"]) == 1
        assert operate(client, event_id, "retry", generation=1).status_code == 409
        with Session(engine) as session:
            assert session.scalar(select(func.sum(MockAttempt.attempts))) == attempts


def test_rules_pinned_at_ingestion_version_immutability_and_lineage(engine, database):
    settings, _ = database
    app = create_app(settings)
    with TestClient(app) as client:
        first = submit(client)
        app.state.rules = RULES.model_copy(update={"owners": ()})
        assert (
            client.post(
                "/v1/events/lead-received",
                json=payload() | {"external_event_id": "changed-version"},
                headers=HEADERS,
            ).status_code
            == 409
        )
        app.state.rules = RULES.model_copy(update={"version": "demo-v2", "owners": ()})
        second = submit(client, payload() | {"external_event_id": "new-version"})
        # A restarted worker with different rules must honor accepted snapshots.
        for _ in range(2):
            process_event(engine, settings, app.state.rules)
        for _ in range(3):
            process_action(engine, settings, MockCRM(engine))
        first_trace = client.get(f"/v1/events/{first}/trace", headers=HEADERS).json()
        second_trace = client.get(f"/v1/events/{second}/trace", headers=HEADERS).json()
        assert first_trace["status"] == "completed" and first_trace["rules_version"] == "demo-v1"
        assert (
            second_trace["status"] == "needs_review" and second_trace["rules_version"] == "demo-v2"
        )
        lineage = client.get(f"/v1/events/{second}/lineage", headers=HEADERS).json()
        assert lineage["organization_first_seen_event_id"] == first
        assert lineage["contact_first_seen_event_id"] == first
        assert len(lineage["external_entities"]) == 2
        assert "morgan@" not in json.dumps(lineage)
        assert len(client.get("/v1/rulesets", headers=HEADERS).json()["items"]) == 2
        assert len(client.get("/v1/workflows?limit=1", headers=HEADERS).json()["items"]) == 1
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(Ruleset)) == 2


def test_diagnostics_reports_backlog_duplicates_heartbeat_staleness(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event_id = submit(client)
        assert (
            client.post("/v1/events/lead-received", json=payload(), headers=HEADERS).status_code
            == 200
        )
        initial = client.get("/v1/diagnostics", headers=HEADERS).json()
        assert initial["backlog"]["inbox"] == 1
        assert initial["backlog"]["oldest_inbox_age_seconds"] >= 0
        assert initial["duplicate_submissions_prevented_since_m2"] == 1
        assert initial["workers"]["status"] == "not_observed_recently"
        worker_id = uuid4()
        heartbeat(engine, worker_id, RULES.digest)
        drain(engine, settings)
        result = client.get("/v1/diagnostics", headers=HEADERS).json()
        assert result["workers"]["status"] == "observed_active"
        assert result["backlog"] == {
            "inbox": 0,
            "actions": 0,
            "oldest_inbox_age_seconds": None,
            "due_actions": 0,
        }
        assert result["completed_in_window"] == 1
        assert result["completed_latency_seconds"]["p95"] is not None
        assert result["completed_per_second_in_window"] == 1 / 3600
        with Session(engine) as session, session.begin():
            session.execute(
                update(WorkerState).values(seen_at=datetime.now(UTC) - timedelta(seconds=20))
            )
        assert (
            client.get("/v1/diagnostics", headers=HEADERS).json()["workers"]["status"]
            == "not_observed_recently"
        )
        # Missing auth and invalid bounded query parameters are rejected.
        assert client.get("/v1/diagnostics").status_code == 401
        assert client.get("/v1/diagnostics?window_seconds=0", headers=HEADERS).status_code == 422
        assert client.get("/v1/workflows?limit=100000", headers=HEADERS).status_code == 422
        assert (
            client.get(f"/v1/events/{event_id}/reconciliation", headers=HEADERS).status_code == 200
        )


def test_operator_mutations_require_demo_auth_keys_and_valid_state(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event_id = submit(client)
        assert operate(client, event_id, "retry").status_code == 409
        assert operate(client, uuid4(), "retry").status_code == 404
        assert (
            client.post(
                f"/v1/events/{event_id}/retry", json={"expected_generation": 0}, headers=HEADERS
            ).status_code
            == 422
        )
        assert (
            client.post(f"/v1/events/{event_id}/retry", json={"expected_generation": 0}).status_code
            == 401
        )
    with TestClient(create_app(settings.model_copy(update={"app_env": "test"}))) as client:
        assert operate(client, event_id, "reconcile").status_code == 403


def test_skip_locked_keeps_other_workflows_moving(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        first = submit(client)
        second = submit(client, payload() | {"external_event_id": "second-event"})
        with Session(engine) as held, held.begin():
            held.scalar(select(SourceEvent).where(SourceEvent.id == UUID(first)).with_for_update())
            assert process_event(engine, settings, RULES)
            with Session(engine) as reader:
                assert reader.get(SourceEvent, UUID(second)).status == "completed"
                assert reader.get(SourceEvent, UUID(first)).status == "pending"
        process_event(engine, settings, RULES)
        with Session(engine) as held, held.begin():
            held.scalar(select(WorkflowRun).where(WorkflowRun.id == UUID(first)).with_for_update())
            assert process_action(engine, settings, MockCRM(engine))
            with Session(engine) as reader:
                assert (
                    reader.scalar(
                        select(func.sum(ActionOutbox.attempts)).where(
                            ActionOutbox.workflow_id == UUID(first)
                        )
                    )
                    == 0
                )
        drain(engine, settings)
        assert client.get("/v1/metrics", headers=HEADERS).json()["workflows_by_status"] == {
            "completed": 2
        }


def test_planning_terminal_retry_uses_pinned_rules_and_preserves_lifetime_attempts(
    engine, database, monkeypatch
):
    from gtm_engine import worker

    settings, _ = database
    settings = settings.model_copy(update={"max_attempts": 1})
    original = worker.plan

    def broken(*args):
        raise RuntimeError("injected local processing failure")

    with TestClient(create_app(settings)) as client:
        event_id = submit(client)
        monkeypatch.setattr(worker, "plan", broken)
        process_event(engine, settings, RULES)
        assert operate(client, event_id, "retry").status_code == 200
        monkeypatch.setattr(worker, "plan", original)
        drain(engine, settings)
        trace = client.get(f"/v1/events/{event_id}/trace", headers=HEADERS).json()
        assert trace["status"] == "completed"
        with Session(engine) as session:
            event = session.get(SourceEvent, UUID(event_id))
            assert event.attempts == 2 and event.attempts_in_cycle == 1


def test_concurrent_distinct_operator_keys_change_generation_once(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event_id = submit(client, payload() | {"demo_failure": "permanent"})
        drain(engine, settings)
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(
                pool.map(
                    lambda i: operate(
                        client, event_id, "retry", key=f"different-{i}", clear_demo_failure=True
                    ),
                    range(8),
                )
            )
        assert sum(r.status_code == 200 for r in responses) == 1
        assert sum(r.status_code == 409 for r in responses) == 7
        with Session(engine) as session:
            assert session.get(WorkflowRun, UUID(event_id)).generation == 1


def test_reconciliation_repairs_mapping_metadata_and_flags_identity_collision(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event_id = submit(client)
        drain(engine, settings)
        with Session(engine) as session, session.begin():
            mapping = session.scalar(
                select(CRMMapping).where(CRMMapping.entity_kind == "organization")
            )
            entity_key, external_id = mapping.entity_key, mapping.external_id
            mapping.provider, mapping.entity_kind, mapping.internal_id = "wrong", "wrong", uuid4()
            mapping.verified_at = None
        fixed = operate(client, event_id, "reconcile")
        assert fixed.json()["repaired"] == 1
        report = client.get(f"/v1/events/{event_id}/reconciliation", headers=HEADERS).json()
        assert all(a["mapping_consistent"] for a in report["actions"])
        with Session(engine) as session, session.begin():
            session.execute(delete(CRMMapping).where(CRMMapping.entity_key == entity_key))
            session.add(CRMMapping(entity_key=f"organization:{uuid4()}", external_id=external_id))
        collision = operate(client, event_id, "reconcile", generation=1)
        assert collision.json()["status"] == "failed"
        assert collision.json()["issues"][0]["code"] == "mapping_identity_conflict"
