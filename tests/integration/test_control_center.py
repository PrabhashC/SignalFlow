from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from gtm_engine.connectors.crm_mock import MockCRM
from gtm_engine.domain.rules import load_rules
from gtm_engine.main import create_app
from gtm_engine.models import ActionOutbox
from gtm_engine.ui_client import APIClient, UISettings
from gtm_engine.worker import process_action, process_event

pytestmark = pytest.mark.postgres
RULES = load_rules("config/demo_rules.toml")


@pytest.fixture
def control_center(engine, database, monkeypatch):
    import gtm_engine.ui_client as module

    settings, _ = database
    with TestClient(create_app(settings)) as backend:

        def bridge(request):
            response = backend.request(
                request.method, str(request.url), headers=request.headers, content=request.content
            )
            return httpx.Response(response.status_code, json=response.json())

        client = APIClient(UISettings(_env_file=None), httpx.MockTransport(bridge))
        monkeypatch.setattr(module, "APIClient", lambda: client)
        yield AppTest.from_file(Path("ui/app.py").resolve(), default_timeout=30).run(), backend


def button(app, label):
    return next(item for item in app.button if item.label == label)


def test_intake_trace_replay_and_record_explorers(control_center, engine, database):
    app, backend = control_center
    settings, _ = database
    assert not app.exception
    assert any("No workflows yet" in message.value for message in app.info)
    app.radio(key="page").set_value("Lead intake").run()
    button(app, "Submit synthetic lead").click().run()
    assert not app.exception
    response = app.session_state["last_submission"]
    assert response["status"] == "accepted"
    assert any(metric.value == "pending" for metric in app.metric)
    process_event(engine, settings, RULES)
    for _ in range(3):
        process_action(engine, settings, MockCRM(engine))
    button(app, "Refresh backend state").click().run()
    assert any(metric.value == "completed" for metric in app.metric)
    button(app, "Replay exact last submission").click().run()
    assert app.session_state["last_submission"]["status"] == "duplicate"
    assert any("unchanged logical" in message.value for message in app.success)
    app.radio(key="page").set_value("Data explorer").run()
    app.selectbox(key="collection_False").set_value("qualifications").run()
    app.checkbox(key="scope_False").check().run()
    assert not app.exception
    assert len(app.dataframe[0].value) == 1
    assert "qualified" in app.dataframe[0].value["decision"].tolist()
    app.selectbox(key="collection_False").set_value("signals").run()
    assert any("not implemented" in info.value for info in app.info)
    app.radio(key="page").set_value("Mock CRM").run()
    app.checkbox(key="scope_True").check().run()
    assert len(app.dataframe[0].value) == 3
    assert app.dataframe[0].value["mapping_matches"].tolist() == [True] * 3
    app.radio(key="page").set_value("Workflows").run()
    app.selectbox(key="chosen_event").set_value(response["event_id"]).run()
    assert app.text_input(key="event_input").value == response["event_id"]
    assert not app.exception
    app.radio(key="page").set_value("Operations").run()
    assert any(metric.label == "Replays prevented" and metric.value == "1" for metric in app.metric)
    assert not app.exception
    app.radio(key="page").set_value("Lead intake").run()
    assert app.text_input(key="source").value == "local_ui_demo"
    assert app.text_input(key="external_event_id").value.startswith("ui-")
    assert not app.exception


@pytest.mark.parametrize("scenario", ["Missing evidence", "Transient CRM failure"])
def test_scenario_decisions_and_retries_are_backend_state(
    control_center, engine, database, scenario
):
    from datetime import UTC, datetime, timedelta

    app, _ = control_center
    settings, _ = database
    app.radio(key="page").set_value("Lead intake").run()
    app.selectbox(key="scenario").set_value(scenario).run()
    button(app, "Submit synthetic lead").click().run()
    assert not app.exception
    process_event(engine, settings, RULES)
    if scenario == "Transient CRM failure":
        for _ in range(3):
            process_action(engine, settings, MockCRM(engine))
        button(app, "Refresh backend state").click().run()
        assert "retry" in app.dataframe[1].value["status"].tolist()
        with Session(engine) as session, session.begin():
            session.execute(
                update(ActionOutbox).values(
                    next_attempt_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
        process_action(engine, settings, MockCRM(engine))
        button(app, "Refresh backend state").click().run()
        assert app.dataframe[1].value["attempts"].tolist()[-1] == 2
        assert any(metric.value == "completed" for metric in app.metric)
    else:
        button(app, "Refresh backend state").click().run()
        assert any(metric.value == "needs review" for metric in app.metric)
        assert any("No CRM actions" in info.value for info in app.info)
    assert not app.exception


def test_leadforge_queue_submission_and_trace(control_center, engine, database, monkeypatch):
    app, backend = control_center
    settings, _ = database
    snapshot = {
        "lead_id": "test-lead",
        "account_id": "test-account",
        "contact_id": "test-contact",
        "source_row": 0,
        "cohort": "2024-09",
        "score_at": "2024-10-01T00:00:00+00:00",
        "account": {"company_name": "Synthetic account"},
        "contact": {"job_title": "Director"},
        "identity_consistent": True,
        "model_score": 0.9,
        "rules_score": 2.0,
        "model_rank": 1,
        "rules_rank": 2,
        "model_selected": True,
        "rules_selected": False,
        "features": {"touches_30": 6},
        "missing_fields": [],
        "score_evidence": [{"feature": "touches_30", "log_odds_contribution": 1.2}],
    }
    report = {
        "overall": {
            "model_precision_at_K": 1.0,
            "rules_precision_at_K": 0.0,
            "model_positive_labels_captured": 1,
            "rules_positive_labels_captured": 0,
            "model_K": 1,
            "rules_K": 1,
            "precision_difference": 1.0,
            "precision_difference_95pct_account_cluster_interval": [0.0, 1.0],
            "eligible": 2,
            "positive_labels": 1,
        },
        "cohorts": [{"cohort": "2024-09"}],
    }
    monkeypatch.setattr(
        "gtm_engine.api.current_run",
        lambda: {
            "run_id": "test-run",
            "freeze": {"bundle_digest": "test-bundle", "model_version": "test-model"},
            "report": report,
            "snapshots": [
                snapshot,
                {**snapshot, "lead_id": "out-of-capacity", "model_selected": False},
            ],
        },
    )
    headers = {"X-API-Key": "local-demo-only"}
    assert backend.get("/v1/leadforge").status_code == 401
    response = backend.post(
        "/v1/leadforge/submit",
        headers=headers,
        json={"run_id": "test-run", "lead_id": "out-of-capacity"},
    )
    assert response.status_code == 422

    app.radio(key="page").set_value("LeadForge").run()
    button(app, "Submit to mock workflow").click().run()
    assert not app.exception
    event = app.session_state["leadforge_submission"]
    assert event["status"] == "accepted"
    process_event(engine, settings, RULES)
    for _ in range(3):
        process_action(engine, settings, MockCRM(engine))
    button(app, "Submit to mock workflow").click().run()
    assert app.session_state["leadforge_submission"]["status"] == "duplicate"
    trace = backend.get(event["trace_url"], headers=headers).json()
    assert trace["status"] == "completed"
    assert len(trace["actions"]) == 3
    evidence = next(
        step["detail"] for step in trace["steps"] if step["step"] == "leadforge_snapshot"
    )
    assert evidence["model_version"] == "test-model"
    assert evidence["model_score"] == 0.9
    assert evidence["snapshot_digest"]
    assert not app.exception
