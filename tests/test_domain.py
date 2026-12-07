import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from gtm_engine.config import Settings
from gtm_engine.domain.rules import load_rules, normalize, qualify, route
from gtm_engine.main import create_app
from gtm_engine.schemas import LeadEvent
from gtm_engine.worker import retry_delay


def sample():
    return json.loads(Path("fixtures/demo_lead_events.json").read_text())[0]


def test_normalization_and_rule_explanation():
    payload = sample()
    payload["company"] = {"name": "  Northstar   Fabrication ", "domain": "NORTHSTAR.EXAMPLE."}
    payload["contact"]["email"] = "Morgan@Northstar.Example"
    lead = normalize(LeadEvent.model_validate(payload))
    assert lead.domain == "northstar.example"
    assert lead.email == "morgan@northstar.example"
    assert lead.name == "Northstar Fabrication"
    rules = load_rules("config/demo_rules.toml")
    assert rules.version == "demo-v1"
    assert rules.digest == load_rules("config/demo_rules.toml").digest
    assert qualify(lead, rules, []) == (
        "qualified",
        ["supported_country", "capability_match", "submitted_identity_present"],
    )
    assert route(lead.domain, rules) == route(lead.domain, rules)
    assert route(lead.domain, rules.model_copy(update={"owners": ()})) is None


@pytest.mark.parametrize(
    "change,decision,reason",
    [
        ({"country": "FR"}, "rejected", "country_not_supported"),
        ({"interest": "consumer gardening"}, "rejected", "capability_not_supported"),
        ({"country": None}, "needs_review", "missing_country"),
        ({"company": {}}, "needs_review", "missing_domain"),
    ],
)
def test_rules(change, decision, reason):
    lead = normalize(LeadEvent.model_validate(sample() | change))
    result, reasons = qualify(lead, load_rules("config/demo_rules.toml"), [])
    assert result == decision
    assert reason in reasons


@pytest.mark.parametrize(
    "change",
    [
        {"source": ""},
        {"external_event_id": ""},
        {"submitted_at": "2026-11-15T12:00:00"},
        {"contact": {"email": "bad"}},
        {"company": {"domain": "https://company.example/path"}},
        {"unexpected": "secret"},
    ],
)
def test_validation(change):
    with pytest.raises(ValidationError):
        LeadEvent.model_validate(sample() | change)


def test_auth_and_sanitized_api_validation():
    with TestClient(create_app(Settings(_env_file=None))) as client:
        assert client.post("/v1/events/lead-received", json=sample()).status_code == 401
        response = client.post(
            "/v1/events/lead-received",
            json=sample() | {"contact": {"email": "do-not-disclose"}},
            headers={"X-API-Key": "local-demo-only"},
        )
        assert response.status_code == 422
        assert "do-not-disclose" not in response.text
        assert client.get("/v1/metrics").status_code == 401
        assert (
            client.get("/v1/events/00000000-0000-0000-0000-000000000000/trace").status_code == 401
        )
        assert (
            client.post(
                "/v1/events/lead-received",
                content="{broken",
                headers={"X-API-Key": "local-demo-only", "Content-Type": "application/json"},
            ).status_code
            == 422
        )


def test_backoff_is_bounded():
    assert [retry_delay(i, 1) for i in (1, 2, 3, 20)] == [1, 2, 4, 60]
