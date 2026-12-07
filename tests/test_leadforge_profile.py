from pathlib import Path

import httpx
import pandas as pd
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from gtm_engine.config import Settings
from gtm_engine.main import create_app
from gtm_engine.prioritization import profile as profiles
from gtm_engine.ui_client import APIClient

START = pd.Timestamp("2024-01-01", tz="UTC")
CUTOFF = START + pd.Timedelta(days=30)
HEADERS = {"X-API-Key": "local-demo-only"}
PARAMS = {"dataset": profiles.DAY30, "lead_id": "lead-1", "day": 30}


def dataset():
    tables = {
        "leads": pd.DataFrame(
            [
                {
                    "lead_id": "lead-1",
                    "lead_created_at": START,
                    "account_id": "account-1",
                    "contact_id": "contact-1",
                }
            ]
        ),
        "accounts": pd.DataFrame(
            [
                {
                    "account_id": "account-1",
                    "created_at": START,
                    "company_name": "Source account",
                }
            ]
        ),
        "contacts": pd.DataFrame(
            [
                {
                    "contact_id": "contact-1",
                    "account_id": "account-1",
                    "created_at": CUTOFF,
                    "job_title": "Source contact",
                }
            ]
        ),
        "touches": pd.DataFrame(
            [
                {
                    "lead_id": "lead-1",
                    "touch_timestamp": t,
                    "touch_type": label,
                }
                for t, label in ((START, "first touch"), (CUTOFF, "cutoff touch"))
            ]
        ),
        "sessions": pd.DataFrame(columns=["lead_id", "session_timestamp"]),
        "sales_activities": pd.DataFrame(columns=["lead_id", "activity_timestamp"]),
    }
    for table in ("sessions", "sales_activities"):
        timestamp = profiles.TABLES[table][0]
        tables[table][timestamp] = pd.to_datetime(tables[table][timestamp], utc=True)
    frozen = {
        "freeze": {"model_version": "model-tag", "protocol": {"baseline_version": "rules-tag"}},
        "snapshots": [
            {
                "lead_id": "lead-1",
                "model_score": 0.6321,
                "rules_score": 2,
                "model_rank": 1,
                "rules_rank": 3,
                "features": {"touches_30": 2},
                "score_evidence": [],
            }
        ],
    }
    return profiles.Dataset(
        Path(), "bundle-tag", {f"tables/{name}.parquet": name for name in tables}, tables, frozen
    )


def test_profile_api_and_ui_exclude_future_and_outcome(monkeypatch):
    source = dataset()
    monkeypatch.setattr(profiles, "load_dataset", lambda _: source)
    with TestClient(create_app(Settings(_env_file=None))) as backend:
        path = "/v1/leadforge/profile"
        assert backend.get(path, params=PARAMS).status_code == 401
        before = backend.get(path, params=PARAMS, headers=HEADERS).json()
        assert before["contact"]["fields"]["job_title"] == "Source contact"
        assert before["score"]["model_score"] == 0.6321
        assert before["score"]["model_version"] == "model-tag"
        assert before["engagement"]["touches"][-1]["source_at"] == CUTOFF.isoformat()
        assert before["engagement"]["touches"][-1]["reference"] == "touches:1"
        assert "contact.email" in before["missing_fields"]

        source.tables["touches"].loc[2] = [
            "lead-1",
            CUTOFF + pd.Timedelta(microseconds=1),
            "FUTURE",
        ]
        source.tables["leads"]["converted_within_90_days"] = "OUTCOME"
        response = backend.get(path, params=PARAMS, headers=HEADERS)
        assert response.json() == before
        assert "FUTURE" not in response.text and "OUTCOME" not in response.text

        def bridge(request):
            if request.url.path != path:
                return httpx.Response(503)
            result = backend.get(path, params=dict(request.url.params), headers=request.headers)
            return httpx.Response(result.status_code, json=result.json())

        monkeypatch.setattr(
            "gtm_engine.ui_client.APIClient",
            lambda: APIClient(transport=httpx.MockTransport(bridge)),
        )
        app = AppTest.from_file(Path("ui/app.py").resolve()).run()
        app.radio(key="page").set_value("Lead Intelligence 360").run()
        next(widget for widget in app.text_input if widget.label == "Lead ID").set_value(
            "lead-1"
        ).run()
        assert not app.exception
        evidence = next(item.value for item in app.dataframe if "Evidence reference" in item.value)
        assert "cutoff touch" in evidence.to_string()
        assert not app.json and not app.code
        assert "FUTURE" not in str(app) and "OUTCOME" not in str(app)


def test_profile_surfaces_conflicting_links_and_absent_score(monkeypatch):
    source = dataset()
    monkeypatch.setattr(profiles, "load_dataset", lambda _: source)
    source.frozen["snapshots"].clear()
    assert profiles.profile(profiles.DAY30, "lead-1", 30)["score"]["status"].startswith("No score")
    source.tables["accounts"] = pd.concat([source.tables["accounts"]] * 2, ignore_index=True)
    source.tables["contacts"].loc[0, "account_id"] = "other-account"
    profile = profiles.profile(profiles.DAY30, "lead-1", 30)
    assert profile["account"] is None and profile["contact"] is None
    assert profile["review"] == ["accounts: ambiguous link", "contacts: account mismatch"]
    assert profile["score"]["status"] == "Identity review required"
