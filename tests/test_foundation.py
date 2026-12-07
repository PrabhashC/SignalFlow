import logging
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from gtm_engine.config import Settings
from gtm_engine.main import create_app


def test_demo_defaults_and_secret_redaction():
    settings = Settings(_env_file=None)
    assert settings.crm_provider == settings.ai_provider == "mock"
    assert settings.allow_external_writes is False
    assert "gtm_local_demo" not in repr(settings)


@pytest.mark.parametrize(
    "override",
    [
        {"allow_external_writes": True},
        {"crm_provider": "hubspot"},
        {"ai_provider": "remote"},
        {"app_env": "production"},
        {"database_url": "sqlite:///test.db"},
    ],
)
def test_unsupported_modes_fail_closed(override):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **override)


def test_health_needs_no_database_and_logs_no_payload(caplog):
    app = create_app(Settings(_env_file=None))
    with TestClient(app) as client, caplog.at_level(logging.INFO, logger="gtm_engine"):
        response = client.get("/health?secret=do-not-log")
    assert response.json() == {"status": "ok", "environment": "demo"}
    UUID(response.headers["X-Correlation-ID"])
    assert "do-not-log" not in caplog.text


@pytest.mark.parametrize("revision, expected", [("0007_handoff_feedback", 200), ("old", 503)])
def test_readiness_requires_expected_schema(monkeypatch, revision, expected):
    app = create_app(Settings(_env_file=None))
    connection = MagicMock()
    connection.execute.return_value.scalar.return_value = revision
    context = MagicMock()
    context.__enter__.return_value = connection
    monkeypatch.setattr(app.state.engine, "connect", lambda: context)
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == expected


def test_readiness_hides_database_errors(monkeypatch):
    app = create_app(Settings(_env_file=None))

    def unavailable():
        raise OperationalError("secret SQL", {}, Exception("password=do-not-disclose"))

    monkeypatch.setattr(app.state.engine, "connect", unavailable)
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}


def test_paired_report_requires_authentication_and_saved_artifacts(tmp_path, monkeypatch):
    app = create_app(Settings(_env_file=None))
    monkeypatch.chdir(tmp_path)
    path = "/v1/leadforge/paired-report"
    headers = {"X-API-Key": "local-demo-only"}
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers=headers).status_code == 404
        saved = tmp_path / "artifacts/leadforge-paired/run-01"
        saved.mkdir(parents=True)
        (saved / "reporting-row.json").write_text('{"run": 1}')
        (saved / "report.json").write_text('{"equal_monthly_slots": {"2025-01": 20}}')
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert response.json() == {
            "row": {"run": 1},
            "report": {"equal_monthly_slots": {"2025-01": 20}},
        }

        assert client.get(path, headers=headers, params={"run": 9}).status_code == 422
        assert client.get(path, headers=headers, params={"run": 2}).status_code == 404
        second = saved.parent / "run-02"
        second.mkdir()
        (second / "reporting-row.json").write_text('{"run": 2}')
        (second / "report.json").write_text('{}')
        (saved.parent / "summary.json").write_text('{"runs": [{"run": 1}, {"run": 2}]}')
        assert client.get(path, headers=headers, params={"run": 2}).json() == {
            "row": {"run": 2},
            "report": {},
            "summary": {"runs": [{"run": 1}, {"run": 2}]},
        }
