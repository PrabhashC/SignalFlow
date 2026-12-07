import json
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from gtm_engine.connectors.crm_mock import MockCRM
from gtm_engine.domain.rules import load_rules
from gtm_engine.main import create_app
from gtm_engine.models import MockRecord, SourceEvent
from gtm_engine.worker import process_action, process_event

pytestmark = pytest.mark.postgres
HEADERS = {"X-API-Key": "local-demo-only"}
RULES = load_rules("config/demo_rules.toml")


def sample():
    return json.loads(Path("fixtures/demo_lead_events.json").read_text())[0]


def test_record_catalog_projection_scope_pagination_and_privacy(engine, database):
    settings, _ = database
    with TestClient(create_app(settings)) as client:
        event = client.post("/v1/events/lead-received", json=sample(), headers=HEADERS).json()[
            "event_id"
        ]
        process_event(engine, settings, RULES)
        for _ in range(3):
            process_action(engine, settings, MockCRM(engine))
        with Session(engine) as session, session.begin():
            session.get(SourceEvent, UUID(event)).raw_payload = {"secret": "do-not-display-source"}
            record = session.scalar(select(MockRecord).where(MockRecord.kind == "upsert_contact"))
            record.payload = record.payload | {"api_key": "do-not-display-key", "secret": "hidden"}
        catalog = client.get("/v1/catalog", headers=HEADERS).json()
        resources = {row["resource"]: row for row in catalog["resources"]}
        assert resources["qualifications"]["storage"] == "projection"
        assert resources["qualifications"]["table"] == "workflow_runs"
        assert resources["opportunities"]["storage"] == "not_implemented"
        for name in resources:
            response = client.get(
                f"/v1/records/{name}", params={"event_id": event}, headers=HEADERS
            )
            assert response.status_code == 200, response.text
            assert "morgan@" not in response.text
            assert "do-not-display" not in response.text
            assert (
                "raw_payload" not in response.json().get("items", [{}])[0]
                if response.json()["items"]
                else True
            )
        crm = client.get("/v1/records/mock_crm_records?limit=1", headers=HEADERS).json()
        assert crm["total"] == 3 and len(crm["items"]) == 1 and crm["has_more"]
        next_page = client.get(
            "/v1/records/mock_crm_records?limit=1&offset=1", headers=HEADERS
        ).json()
        assert next_page["items"][0]["entity_key"] != crm["items"][0]["entity_key"]
        assert all(
            item["mapping_matches"]
            for item in client.get("/v1/records/mock_crm_records", headers=HEADERS).json()["items"]
        )
        assert (
            client.get("/v1/records/contacts", headers=HEADERS).json()["items"][0]["email"]
            == "[redacted]"
        )
        assert client.get("/v1/records/source_events").status_code == 401
        assert client.get("/v1/catalog").status_code == 401
        assert client.get("/v1/records/pg_authid", headers=HEADERS).status_code == 404
        assert client.post("/v1/records/contacts", json={}, headers=HEADERS).status_code == 405
        assert client.get("/v1/records/contacts?limit=10000", headers=HEADERS).status_code == 422
        assert client.get("/v1/records/contacts?event_id=bad", headers=HEADERS).status_code == 422
        assert (
            client.get(
                "/v1/records/contacts?event_id=00000000-0000-0000-0000-000000000000",
                headers=HEADERS,
            ).status_code
            == 404
        )


def test_fault_scenarios_disabled_outside_demo(engine, database):
    settings, _ = database
    with TestClient(create_app(settings.model_copy(update={"app_env": "test"}))) as client:
        assert (
            client.get("/v1/diagnostics", headers=HEADERS).json()["scenario_controls_enabled"]
            is False
        )
        assert (
            client.post(
                "/v1/events/lead-received",
                json=sample() | {"demo_failure": "transient_once"},
                headers=HEADERS,
            ).status_code
            == 403
        )
