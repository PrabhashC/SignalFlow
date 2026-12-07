from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from streamlit.testing.v1 import AppTest

from gtm_engine.ui_client import APIClient, APIError, UISettings


@pytest.mark.parametrize(
    "url",
    [
        "https://public.example",
        "http://api.evil.example",
        "http://user:secret@localhost",
        "http://127.0.0.1/path",
    ],
)
def test_ui_backend_is_local_only(url):
    with pytest.raises(ValidationError):
        UISettings(_env_file=None, api_base_url=url)


@pytest.mark.parametrize("status", [401, 403, 409, 422, 503, 500])
def test_client_error_does_not_echo_remote_details_or_key(status):
    settings = UISettings(_env_file=None, dev_api_key="secret-dev-key")
    transport = httpx.MockTransport(
        lambda _: httpx.Response(status, json={"detail": "private-remote-error"})
    )
    with pytest.raises(APIError) as error:
        APIClient(settings, transport).get("/v1/metrics")
    assert "private-remote-error" not in str(error.value)
    assert "secret-dev-key" not in str(error.value)


def test_intake_transport_preserves_exact_body_headers_and_response():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(202, json={"status": "accepted", "event_id": "demo"})

    client = APIClient(UISettings(_env_file=None), httpx.MockTransport(respond))
    result = client.submit({"source": "demo", "external_event_id": "same-key"})
    assert result["status"] == "accepted" and result["http_status"] == 202
    assert requests[0].headers["X-API-Key"] == "local-demo-only"
    assert b"same-key" in requests[0].content


def test_unavailable_api_has_no_fake_metrics(monkeypatch):
    import gtm_engine.ui_client as module

    class Unavailable:
        def get(self, *args, **kwargs):
            raise APIError("Cannot reach the local API.")

    monkeypatch.setattr(module, "APIClient", Unavailable)
    app = AppTest.from_file(Path("ui/app.py").resolve(), default_timeout=10).run()
    assert not app.exception
    assert any("No stored or sample metrics" in caption.value for caption in app.caption)
    assert app.metric[0].value == "Unavailable"
    app.radio(key="page").set_value("Lead intake").run()
    assert next(button for button in app.button if button.label == "Submit synthetic lead").disabled
