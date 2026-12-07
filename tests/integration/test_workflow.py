import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from gtm_engine.connectors.crm_base import TransientCRMError
from gtm_engine.connectors.crm_mock import MockCRM
from gtm_engine.domain.rules import load_rules
from gtm_engine.main import create_app
from gtm_engine.models import ActionOutbox, AuditEntry, MockReceipt, SourceEvent, WorkflowRun
from gtm_engine.worker import process_action, process_event

pytestmark = pytest.mark.postgres
HEADERS = {"X-API-Key": "local-demo-only"}
RULES = load_rules("config/demo_rules.toml")


def fixture(index=0):
    return json.loads(Path("fixtures/demo_lead_events.json").read_text())[index]


def submit(client, payload=None):
    response = client.post("/v1/events/lead-received", json=payload or fixture(), headers=HEADERS)
    assert response.status_code == 202, response.text
    return response.json()["trace_url"]


def drain(engine, settings, crm=None):
    crm = crm or MockCRM(engine)
    for _ in range(30):
        event_work = process_event(engine, settings, RULES)
        action_work = process_action(engine, settings, crm)
        if not event_work and not action_work:
            break


def due_now(engine):
    with Session(engine) as session, session.begin():
        session.execute(
            update(ActionOutbox).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        )


def test_e2e_replay_and_canonical_dedup(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        url = submit(client)
        assert client.get(url, headers=HEADERS).json()["status"] == "pending"
        drain(engine, settings)
        trace = client.get(url, headers=HEADERS).json()
        assert trace["status"] == "completed"
        assert trace["decision"] == "qualified"
        assert [action["status"] for action in trace["actions"]] == ["succeeded"] * 3
        assert {"accepted", "normalized", "qualified", "owner_assigned", "completed"} <= {
            step["step"] for step in trace["steps"]
        }
        assert trace["rules_version"] == "demo-v1"
        assert "morgan@" not in json.dumps(trace)
        before = client.get("/v1/metrics", headers=HEADERS).json()
        replay = client.post("/v1/events/lead-received", json=fixture(), headers=HEADERS)
        assert replay.status_code == 200
        assert replay.json()["status"] == "duplicate"
        drain(engine, settings)
        assert client.get("/v1/metrics", headers=HEADERS).json() == before | {
            "duplicate_submissions": before["duplicate_submissions"] + 1
        }
        changed = fixture() | {"interest": "changed"}
        assert (
            client.post("/v1/events/lead-received", json=changed, headers=HEADERS).status_code
            == 409
        )
        second = fixture() | {"external_event_id": "same-company-new-event"}
        second["contact"]["email"] = "MORGAN@NORTHSTAR.EXAMPLE"
        submit(client, second)
        drain(engine, settings)
        after = client.get("/v1/metrics", headers=HEADERS).json()
        assert after["organizations"] == after["contacts"] == 1
        assert after["mock_records"] == 4  # shared company/contact, two event-specific tasks
        assert after["mock_receipts"] == 6
        assert after["mean_completed_latency_seconds"] is not None


def test_concurrent_duplicate_requests_and_workers(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(
                pool.map(
                    lambda _: client.post(
                        "/v1/events/lead-received", json=fixture(), headers=HEADERS
                    ),
                    range(16),
                )
            )
        assert sum(r.status_code == 202 for r in responses) == 1
        assert sum(r.status_code == 200 for r in responses) == 15
        assert len({r.json()["event_id"] for r in responses}) == 1
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: drain(engine, settings), range(4)))
        metrics = client.get("/v1/metrics", headers=HEADERS).json()
        assert metrics["events"] == 1
        assert metrics["mock_records"] == metrics["mock_receipts"] == metrics["actions"] == 3
        assert metrics["workflows_by_status"] == {"completed": 1}


def test_concurrent_distinct_events_resolve_one_identity(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        for index in range(8):
            submit(client, fixture() | {"external_event_id": f"distinct-{index}"})
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: drain(engine, settings), range(4)))
        metrics = client.get("/v1/metrics", headers=HEADERS).json()
        assert metrics["organizations"] == metrics["contacts"] == 1
        assert metrics["mock_records"] == 10
        assert metrics["workflows_by_status"] == {"completed": 8}


def test_transient_retry_backoff_and_success(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        url = submit(client, fixture(1))
        process_event(engine, settings, RULES)
        for _ in range(3):
            process_action(engine, settings, MockCRM(engine))
        trace = client.get(url, headers=HEADERS).json()
        assert trace["actions"][-1]["status"] == "retry"
        assert trace["actions"][-1]["attempts"] == 1
        with Session(engine) as session:
            action = session.scalar(select(ActionOutbox).where(ActionOutbox.status == "retry"))
            assert action.next_attempt_at > datetime.now(UTC) - timedelta(seconds=1)
        # Move the clock boundary in persisted state instead of sleeping.
        due_now(engine)
        drain(engine, settings)
        trace = client.get(url, headers=HEADERS).json()
        assert trace["status"] == "completed"
        assert trace["actions"][-1]["attempts"] == 2
        metrics = client.get("/v1/metrics", headers=HEADERS).json()
        assert metrics["mock_records"] == metrics["mock_receipts"] == 3


@pytest.mark.parametrize("mode", ["permanent", "exhausted"])
def test_terminal_failures_visible(engine, database, mode):
    settings, _ = database
    crm = MockCRM(engine)
    if mode == "exhausted":

        class AlwaysUnavailable:
            def execute(self, *args):
                raise TransientCRMError("must-not-leak-secret")

        crm = AlwaysUnavailable()
    with TestClient(create_app(settings)) as client:
        url = submit(
            client, fixture() | {"demo_failure": "permanent" if mode == "permanent" else "none"}
        )
        process_event(engine, settings, RULES)
        for _ in range(10):
            process_action(engine, settings, crm)
            due_now(engine)
        trace = client.get(url, headers=HEADERS).json()
        assert trace["status"] == "failed"
        failed = [action for action in trace["actions"] if action["status"] == "failed"]
        assert len(failed) == 1
        assert failed[0]["attempts"] == (1 if mode == "permanent" else settings.max_attempts)
        assert "must-not-leak-secret" not in json.dumps(trace)
        if mode == "exhausted":
            assert [a["status"] for a in trace["actions"]] == ["failed", "cancelled", "cancelled"]


def test_crash_after_external_commit_is_repeatable(engine, database):
    settings, _ = database
    real = MockCRM(engine)

    class CrashAfterCommit:
        def execute(self, *args):
            real.execute(*args)
            raise RuntimeError("simulated process death after external commit")

    with TestClient(create_app(settings)) as client:
        url = submit(client)
        process_event(engine, settings, RULES)
        with pytest.raises(RuntimeError):
            process_action(engine, settings, CrashAfterCommit())
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(MockReceipt)) == 1
            assert session.scalar(select(func.sum(ActionOutbox.attempts))) == 0
        drain(engine, settings)
        assert client.get(url, headers=HEADERS).json()["status"] == "completed"
        metrics = client.get("/v1/metrics", headers=HEADERS).json()
        assert metrics["mock_records"] == metrics["mock_receipts"] == 3


@pytest.mark.parametrize("mode", ["incomplete", "rejected", "no_owner", "ambiguous"])
def test_non_qualified_paths(engine, database, mode):
    settings, _ = database
    rules = RULES
    payload = fixture()
    if mode == "incomplete":
        payload = fixture(2)
    elif mode == "rejected":
        payload["country"] = "FR"
    elif mode == "no_owner":
        rules = RULES.model_copy(update={"owners": ()})
    else:
        payload["company"] = {"name": "Northstar Fabrication"}
    app = create_app(settings)
    app.state.rules = rules
    with TestClient(app) as client:
        url = submit(client, payload)
        process_event(engine, settings, rules)
        trace = client.get(url, headers=HEADERS).json()
        assert trace["decision"] == ("rejected" if mode == "rejected" else "needs_review")
        assert trace["owner"] is None
        assert trace["actions"] == []
        assert trace["reasons"]
        assert "review_queued" in {s["step"] for s in trace["steps"]} or mode == "rejected"


def test_event_planning_rolls_back_then_retries(engine, database, monkeypatch):
    settings, _ = database
    from gtm_engine import worker

    original = worker.plan

    def broken(session, event, rules):
        original(session, event, rules)
        raise RuntimeError("simulated planning crash")

    with TestClient(create_app(settings)) as client:
        url = submit(client)
        monkeypatch.setattr(worker, "plan", broken)
        process_event(engine, settings, RULES)
        metrics = client.get("/v1/metrics", headers=HEADERS).json()
        assert metrics["actions"] == metrics["organizations"] == metrics["contacts"] == 0
        with Session(engine) as session, session.begin():
            session.execute(
                update(SourceEvent).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        monkeypatch.setattr(worker, "plan", original)
        drain(engine, settings)
        assert client.get(url, headers=HEADERS).json()["status"] == "completed"
        with Session(engine) as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(AuditEntry)
                    .where(AuditEntry.step == "actions_planned")
                )
                == 1
            )
            assert session.scalar(select(WorkflowRun.error_code)) is None


def test_contact_conflict_is_reviewed_without_new_identity(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        submit(client)
        drain(engine, settings)
        payload = fixture() | {"external_event_id": "conflicting-company"}
        payload["company"] = {"name": "Another Company", "domain": "another.example"}
        url = submit(client, payload)
        drain(engine, settings)
        trace = client.get(url, headers=HEADERS).json()
        assert trace["decision"] == "needs_review"
        assert trace["reasons"] == ["contact_organization_conflict"]
        metrics = client.get("/v1/metrics", headers=HEADERS).json()
        assert metrics["organizations"] == metrics["contacts"] == 1
        assert metrics["mock_records"] == 3


def test_api_contract_errors(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        payload = fixture()
        del payload["external_event_id"]
        response = client.post("/v1/events/lead-received", json=payload, headers=HEADERS)
        assert response.status_code == 422
        assert "morgan@" not in response.text
        assert (
            client.post(
                "/v1/events/lead-received",
                json=fixture(),
                headers={**HEADERS, "Idempotency-Key": "wrong"},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/v1/events/00000000-0000-0000-0000-000000000000/trace", headers=HEADERS
            ).status_code
            == 404
        )
        assert client.get("/v1/metrics", headers=HEADERS).json()["events"] == 0
