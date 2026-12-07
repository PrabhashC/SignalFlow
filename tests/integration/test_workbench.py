from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from gtm_engine.main import create_app
from gtm_engine.prioritization import workbench
from gtm_engine.prioritization.evaluate import ranks

pytestmark = pytest.mark.postgres
COHORT = "2025-01"
API = "/v1/leadforge/workbench"
LEADS = ["a", "b", "c", "d", "e", "f"]
HEADERS = {"X-API-Key": "local-demo-only"}


@pytest.fixture
def backend(engine, database, monkeypatch):
    monkeypatch.setattr(
        workbench, "catalog", lambda: ("fingerprint", pd.Series(COHORT, index=LEADS))
    )

    def scores(day):
        frame = pd.DataFrame({"cohort": COHORT, "source_row": range(6)}, index=LEADS)
        if day == 30:
            frame = frame.iloc[:-1]
        values = np.ones(len(frame))
        model, _ = ranks(frame, values, 0.20)
        frame["source_row"] = frame["source_row"].iloc[::-1].to_numpy()
        rules, _ = ranks(frame, values, 0.20)
        return (
            pd.DataFrame(
                {
                    "model_rank": model,
                    "rules_rank": rules,
                    "model_score": values,
                    "rules_score": values,
                },
                index=frame.index,
            ),
            None,
            "frozen-model",
            None,
        )

    def profile(_, lead_id, day):
        return {
            "snapshot_id": f"{lead_id}-day-{day}",
            "score": {"status": "Scored"},
            "engagement": {
                "touches": [{"reference": "early"}]
                + ([{"reference": "later"}] if day == 30 else []),
                "sessions": [],
                "sales_activities": [],
            },
        }

    monkeypatch.setattr(workbench, "timing_scores", scores)
    monkeypatch.setattr(workbench, "profile", profile)
    with TestClient(create_app(database[0])) as client:
        yield client


def test_frozen_queue_rounding_ties_and_replay(backend):
    assert backend.get(f"{API}/queue", params={"cohort": COHORT}).status_code == 401

    def queue(day, budget, cohort=COHORT):
        return backend.get(
            f"{API}/queue", headers=HEADERS, params={"cohort": cohort, "day": day, "budget": budget}
        ).json()

    assert queue(14, "20%")["policy"]["slots"] == 2
    assert queue(30, "20%")["policy"]["slots"] == 1
    for day in (14, 30):
        result = queue(day, "equal")
        assert (
            result["policy"]["slots"] == result["model_selected"] == result["rules_selected"] == 1
        )
        assert result["items"][0]["lead_id"] == "a" and result["items"][0]["model_rank"] == 1
        assert result["overlap"] == 0
    assert queue(14, "10%")["policy"]["slots"] == 1
    assert queue(14, "30%")["policy"]["slots"] == 2
    assert queue(14, "20%", "2025-02")["items"] == []
    assert queue(14, "20%", "2025-02")["policy"]["slots"] == 0
    before = backend.get("/v1/metrics", headers=HEADERS).json()["actions"]
    replay = backend.get(
        f"{API}/replay",
        headers=HEADERS,
        params={"cohort": COHORT, "lead_id": "f", "budget": "equal"},
    ).json()
    assert replay["day14"]["eligible"] and not replay["day30"]["eligible"]
    assert replay["day14"]["ranking"]["rules_selected"]
    assert replay["day30"]["ranking"] is None
    assert replay["additional_evidence"]["touches"] == [{"reference": "later"}]
    assert "outcome" not in str(replay) and "decision" not in str(replay)
    assert backend.get("/v1/metrics", headers=HEADERS).json()["actions"] == before


def test_concurrent_last_slot_override_deferral_and_history(backend):
    def body(lead_id, **changes):
        return {
            "request_id": str(uuid4()),
            "lead_id": lead_id,
            "cohort": COHORT,
            "day": 30,
            "budget": "20%",
            "method": "model",
            "action": "select",
            "reason": "Review evidence",
            "snapshot_id": f"{lead_id}-day-30",
            **changes,
        }

    def post(payload):
        return backend.post(f"{API}/decisions", headers=HEADERS, json=payload)

    def history():
        return backend.get(f"{API}/decisions", headers=HEADERS, params={"cohort": COHORT}).json()

    pending = [body("a"), body("b")]
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(post, pending))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(i for i, response in enumerate(responses) if response.status_code == 200)
    selected = responses[winner].json()
    assert post(pending[winner]).json() == selected
    assert post(body("d", day=14, snapshot_id="d-day-14")).status_code == 409
    assert post(body("f")).status_code == 409
    assert post(body("c", snapshot_id="stale")).status_code == 409
    override = post(body("c", action="override", replaces_id=selected["id"])).json()
    assert override["replaces_id"] == selected["id"]
    assert history()["active"] == [override]
    assert post(body("d", action="override", replaces_id=selected["id"])).status_code == 409
    deferred = post(body("c", action="defer", replaces_id=override["id"])).json()
    state = history()
    assert not state["active"]
    assert state["history"] == [deferred, override, selected]
    assert override["actor"] == "local-demo-operator"
    assert override["snapshot_id"] == "c-day-30"
    assert backend.get("/v1/metrics", headers=HEADERS).json()["actions"] == 0


def test_proposal_revision_approval_and_dismissal(backend, monkeypatch):
    from test_recommendations import example_snapshot

    recommendations = "/v1/leadforge/recommendations"

    def source(_, lead_id, day):
        return {**example_snapshot(), "snapshot_id": f"{lead_id}-day-{day}"}

    monkeypatch.setattr("gtm_engine.prioritization.recommendations.profile", source)

    def select(lead_id):
        response = backend.post(
            f"{API}/decisions",
            headers=HEADERS,
            json={
                "request_id": str(uuid4()),
                "lead_id": lead_id,
                "cohort": COHORT,
                "day": 14,
                "budget": "20%",
                "method": "model",
                "action": "select",
                "reason": "Review evidence",
                "snapshot_id": f"{lead_id}-day-14",
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    def create(decision, **changes):
        return backend.post(
            recommendations,
            headers=HEADERS,
            json={"review_id": decision["id"], "snapshot_id": decision["snapshot_id"], **changes},
        )

    def dispose(proposal, decision, **changes):
        return backend.post(
            f"{recommendations}/{proposal['id']}/dispositions",
            headers=HEADERS,
            json={
                "decision": decision,
                "reason": "Operator reviewed the evidence",
                "revision": proposal["revision"],
                "payload_digest": proposal["payload_digest"],
                **changes,
            },
        )

    first = select("a")
    assert (
        backend.post(
            recommendations, json={"review_id": first["id"], "snapshot_id": first["snapshot_id"]}
        ).status_code
        == 401
    )
    initial = create(first).json()
    assert initial["status"] == "pending"
    assert create(first).json()["id"] == initial["id"]
    assert (
        dispose(
            initial, "edit", edited_payload={**initial["payload"], "action": "send_email"}
        ).status_code
        == 422
    )
    assert (
        dispose(
            initial, "edit", edited_payload={**initial["payload"], "evidence_refs": ["future"]}
        ).status_code
        == 409
    )
    changed = {**initial["payload"], "title": "Verify the lead before preparing follow-up"}
    edited = dispose(initial, "edit", edited_payload=changed).json()
    assert edited["revision"] == 2 and edited["status"] == "pending"
    assert edited["original"]["payload"] == initial["payload"]
    assert dispose(initial, "approve").status_code == 409
    assert dispose(edited, "approve", edited_payload=changed).status_code == 409
    approved = dispose(edited, "approve").json()
    assert approved["status"] == "approved" and approved["payload"] == changed
    assert [(item["revision"], item["decision"]) for item in approved["history"]] == [
        (2, "edit"),
        (2, "approve"),
    ]
    assert approved["history"][-1]["payload"] == changed

    second = select("b")
    candidate = create(second).json()
    assert dispose(candidate, "reject").json()["status"] == "rejected"
    assert create(second).status_code == 409
    reopened = create(second, reconsider_reason="Review requested again by operator").json()
    assert reopened["id"] != candidate["id"]
    history = backend.get(
        recommendations, headers=HEADERS, params={"review_id": second["id"]}
    ).json()
    assert [item["status"] for item in history["proposals"]] == ["pending", "rejected"]
    release = backend.post(
        f"{API}/decisions",
        headers=HEADERS,
        json={
            "request_id": str(uuid4()),
            "lead_id": "b",
            "cohort": COHORT,
            "day": 14,
            "budget": "20%",
            "method": "model",
            "action": "defer",
            "reason": "Release slot",
            "snapshot_id": second["snapshot_id"],
            "replaces_id": second["id"],
        },
    )
    assert release.status_code == 200
    assert dispose(reopened, "approve").status_code == 409
    assert backend.get("/v1/metrics", headers=HEADERS).json()["actions"] == 0


@pytest.fixture
def approved_proposal(backend, monkeypatch):
    from test_recommendations import example_snapshot

    def source(_, lead_id, day):
        snapshot = example_snapshot()
        snapshot["account"]["fields"] = {"account_id": "demo-account"}
        return {**snapshot, "snapshot_id": f"{lead_id}-day-{day}", "score": {"status": "Scored"}}

    monkeypatch.setattr("gtm_engine.prioritization.recommendations.profile", source)
    selection_request = {
        "request_id": str(uuid4()),
        "lead_id": "a",
        "cohort": COHORT,
        "day": 14,
        "budget": "20%",
        "method": "model",
        "action": "select",
        "reason": "Review evidence",
        "snapshot_id": "a-day-14",
    }
    selection = backend.post(f"{API}/decisions", headers=HEADERS, json=selection_request).json()
    recommendation = "/v1/leadforge/recommendations"
    initial = backend.post(
        recommendation,
        headers=HEADERS,
        json={"review_id": selection["id"], "snapshot_id": selection["snapshot_id"]},
    ).json()
    handoff = f"/v1/leadforge/handoffs/{initial['id']}"
    request = {"revision": initial["revision"], "payload_digest": initial["payload_digest"]}
    assert backend.post(handoff, headers=HEADERS, json=request).status_code == 409
    approved = backend.post(
        f"{recommendation}/{initial['id']}/dispositions",
        headers=HEADERS,
        json={**request, "decision": "approve", "reason": "Approved for local task"},
    ).json()
    assert approved["status"] == "approved"
    return handoff, request, selection, selection_request


def test_handoff_concurrent_retry_overdue_and_completion(
    backend, approved_proposal, database, engine
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update
    from sqlalchemy.orm import Session

    from gtm_engine.connectors.crm_mock import MockCRM
    from gtm_engine.models import ActionOutbox, MockRecord
    from gtm_engine.prioritization.handoffs import escalate_overdue
    from gtm_engine.worker import process_action

    endpoint, body, _, _ = approved_proposal
    assert backend.post(endpoint, json=body).status_code == 401
    assert backend.post(endpoint, headers=HEADERS, json={**body, "revision": 2}).status_code == 409
    assert (
        backend.post(
            endpoint, headers=HEADERS, json={**body, "payload_digest": "wrong"}
        ).status_code
        == 409
    )

    def submit(_):
        return backend.post(
            endpoint, headers=HEADERS, json={**body, "demo_failure": "transient_once"}
        )

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(submit, range(2)))
    assert all(response.status_code == 200 for response in responses)
    states = [response.json() for response in responses]
    assert sorted(item["duplicate"] for item in states) == [False, True]
    assert states[0]["workflow_id"] == states[1]["workflow_id"]
    assert (
        backend.post(
            endpoint + "/complete", headers=HEADERS, json={"reason": "Finished"}
        ).status_code
        == 409
    )
    crm = MockCRM(engine)
    assert process_action(engine, database[0], crm)
    assert backend.get(endpoint, headers=HEADERS).json()["handoff"]["delivery"] == "retry"
    with Session(engine) as session, session.begin():
        session.execute(update(ActionOutbox).values(next_attempt_at=datetime.now(UTC)))
    assert process_action(engine, database[0], crm)
    state = backend.get(endpoint, headers=HEADERS).json()["handoff"]
    assert state["delivery"] == "succeeded" and state["task"] == "open" and state["attempts"] == 2
    assert state["owner"] and state["external_id"]
    with Session(engine) as session:
        from sqlalchemy import select

        record = session.scalar(select(MockRecord))
        assert record.payload["summary"] and record.payload["evidence_refs"]
        assert record.payload["open_questions"] == ["contact.email"]
        assert record.payload["provenance"]["approved_payload_digest"] == body["payload_digest"]
    now = datetime.now(UTC) + timedelta(days=3)
    assert escalate_overdue(engine, now) == 1
    assert escalate_overdue(engine, now) == 0
    assert backend.get(endpoint, headers=HEADERS).json()["handoff"]["task"] == "overdue"
    for _ in range(2):
        completed = backend.post(
            endpoint + "/complete", headers=HEADERS, json={"reason": "Finished local review"}
        ).json()
        assert completed["task"] == "completed" and completed["delivery"] == "succeeded"
    steps = [
        item["step"] for item in backend.get(state["trace_url"], headers=HEADERS).json()["steps"]
    ]
    assert steps.count("handoff_task_completed") == steps.count("handoff_task_overdue") == 1
    assert "action_retry" in steps and "action_succeeded" in steps
    assert backend.get("/v1/metrics", headers=HEADERS).json()["mock_records"] == 1


def test_handoff_crash_after_external_write_reconciles(
    backend, approved_proposal, database, engine
):
    from gtm_engine.connectors.crm_mock import MockCRM
    from gtm_engine.worker import process_action

    endpoint, body, _, _ = approved_proposal
    state = backend.post(endpoint, headers=HEADERS, json=body).json()

    class LostAcknowledgement(MockCRM):
        def execute(self, action_key, kind, payload):
            super().execute(action_key, kind, payload)
            raise RuntimeError("Worker crashed after the receipt committed")

    with pytest.raises(RuntimeError, match="receipt committed"):
        process_action(engine, database[0], LostAcknowledgement(engine))
    assert backend.get(endpoint, headers=HEADERS).json()["handoff"]["delivery"] == "pending"
    assert backend.get("/v1/metrics", headers=HEADERS).json()["mock_records"] == 1
    repaired = backend.post(
        f"/v1/events/{state['workflow_id']}/reconcile",
        headers={**HEADERS, "Idempotency-Key": str(uuid4())},
        json={"expected_generation": 0},
    ).json()
    assert repaired["repaired"] == 1
    assert backend.get(endpoint, headers=HEADERS).json()["handoff"]["delivery"] == "succeeded"
    assert not process_action(engine, database[0], MockCRM(engine))
    assert backend.get("/v1/metrics", headers=HEADERS).json()["mock_records"] == 1


def test_handoff_blocks_superseded_selection(backend, approved_proposal):
    endpoint, body, selection, original = approved_proposal
    released = backend.post(
        f"{API}/decisions",
        headers=HEADERS,
        json={
            **original,
            "request_id": str(uuid4()),
            "action": "defer",
            "replaces_id": selection["id"],
        },
    )
    assert released.status_code == 200
    assert backend.post(endpoint, headers=HEADERS, json=body).status_code == 409
    assert backend.get("/v1/metrics", headers=HEADERS).json()["actions"] == 0


@pytest.mark.parametrize("failure", ["unassigned", "permanent"])
def test_handoff_unresolved_owner_or_terminal_error(
    failure, backend, approved_proposal, database, engine
):
    from gtm_engine.connectors.crm_mock import MockCRM
    from gtm_engine.worker import process_action

    endpoint, body, _, _ = approved_proposal
    if failure == "unassigned":
        backend.app.state.rules = backend.app.state.rules.model_copy(update={"owners": ()})
    state = backend.post(
        endpoint, headers=HEADERS, json={**body, "demo_failure": "permanent"}
    ).json()
    processed = process_action(engine, database[0], MockCRM(engine))
    state = backend.get(endpoint, headers=HEADERS).json()["handoff"]
    assert state["task"] == "unavailable"
    if failure == "unassigned":
        assert not processed and state["delivery"] == "needs_review" and state["owner"] is None
    else:
        assert (
            processed and state["delivery"] == "failed" and state["error_code"] == "crm_permanent"
        )
        repaired = backend.post(
            f"/v1/events/{state['workflow_id']}/retry",
            headers={**HEADERS, "Idempotency-Key": str(uuid4())},
            json={"expected_generation": 0, "clear_demo_failure": True},
        )
        assert repaired.status_code == 200
        assert process_action(engine, database[0], MockCRM(engine))
        assert backend.get(endpoint, headers=HEADERS).json()["handoff"]["task"] == "open"


def test_feedback_replays_out_of_order_and_reconciles_metrics(
    backend, approved_proposal, database, engine
):
    from uuid import UUID

    from sqlalchemy.orm import Session

    from gtm_engine.connectors.crm_mock import MockCRM
    from gtm_engine.models import SourceEvent
    from gtm_engine.worker import process_action

    endpoint, body, _, _ = approved_proposal
    path = f"/v1/leadforge/feedback/{endpoint.rsplit('/', 1)[1]}"
    metrics_path = "/v1/leadforge/evaluation"
    observation = {
        "request_id": str(uuid4()),
        "outcome": "useful",
        "note": "Account context helped",
    }

    def post(payload):
        return backend.post(path, headers=HEADERS, json=payload)

    queue_args = {"headers": HEADERS, "params": {"cohort": COHORT, "day": 14}}
    queue_before = backend.get(f"{API}/queue", **queue_args).json()
    assert backend.post(path, json=observation).status_code == 401
    dispatched = backend.post(endpoint, headers=HEADERS, json=body).json()
    assert post(observation).status_code == 409
    assert backend.post(endpoint, headers=HEADERS, json=body).json()["duplicate"]
    assert process_action(engine, database[0], MockCRM(engine))
    first = post(observation).json()
    assert not first["duplicate"]
    assert post(observation).json() == {**first, "duplicate": True}
    assert post({**observation, "note": "Different observation"}).status_code == 409
    with Session(engine) as session:
        observed = session.get(SourceEvent, UUID(dispatched["workflow_id"])).received_at.isoformat()
    earlier = post(
        {
            **observation,
            "request_id": str(uuid4()),
            "observed_at": observed,
            "outcome": "needs_changes",
        }
    ).json()["feedback"]
    trail = backend.get(path, headers=HEADERS).json()
    assert trail["feedback"] == [earlier, first["feedback"]]
    assert any(event["type"] == "handoff_duplicate_prevented" for event in trail["events"])
    assert backend.get(f"{API}/queue", **queue_args).json() == queue_before
    report = backend.get(metrics_path, headers=HEADERS).json()
    assert report["counts"]["feedback_observations"] == 2
    assert report["counts"]["incomplete_delivered_tasks"] == 1
    assert report["rates"]["approval"] == {"numerator": 1, "denominator": 1}
    assert report["rates"]["completion"] == {"numerator": 0, "denominator": 1}
    assert report["rates"]["duplicate_prevention"] == {"numerator": 1, "denominator": 2}
    assert report["source_ids"]["feedback_ids"] == sorted(
        [earlier["request_id"], first["feedback"]["request_id"]]
    )
    assert (
        backend.post(
            endpoint + "/complete", headers=HEADERS, json={"reason": "Closed mock review"}
        ).status_code
        == 200
    )
    report = backend.get(metrics_path, headers=HEADERS).json()
    assert report["rates"]["completion"] == {"numerator": 1, "denominator": 1}
    assert report["counts"]["incomplete_delivered_tasks"] == 0
    assert report["approval_to_receipt_seconds"]["observed"] == 1
