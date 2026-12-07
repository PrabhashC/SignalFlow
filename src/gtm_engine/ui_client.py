"""HTTP-only client for the control center; no database or domain logic."""

from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class UISettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    api_base_url: str = "http://127.0.0.1:8000"
    dev_api_key: SecretStr = SecretStr("local-demo-only")

    @field_validator("api_base_url")
    @classmethod
    def local_backend(cls, value: str) -> str:
        url = urlsplit(value)
        _ = url.port  # Reject malformed ports before constructing any requests.
        if (
            url.scheme != "http"
            or url.hostname not in {"localhost", "127.0.0.1", "::1", "api"}
            or url.username
            or url.password
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
        ):
            raise ValueError("Use a local HTTP API origin")
        return value.rstrip("/")


class APIError(Exception):
    def __init__(self, message: str, status: int | None = None):
        self.message, self.status = message, status
        super().__init__(message)


class APIClient:
    def __init__(self, settings: UISettings | None = None, transport=None):
        self.settings = settings or UISettings()
        self.transport = transport

    def request(self, method: str, path: str, *, body=None, params=None, request_key=None) -> dict:
        headers = {"X-API-Key": self.settings.dev_api_key.get_secret_value()}
        if request_key:
            headers["Idempotency-Key"] = request_key
        try:
            with httpx.Client(
                base_url=self.settings.api_base_url,
                headers=headers,
                timeout=5,
                trust_env=False,
                follow_redirects=False,
                transport=self.transport,
            ) as client:
                response = client.request(method, path, json=body, params=params)
        except httpx.RequestError:
            raise APIError(
                "Cannot reach the local API. Check that the backend is running."
            ) from None
        if response.status_code not in {200, 202}:
            messages = {
                401: "API authentication failed. Check the server-side DEV_API_KEY settings.",
                403: "This action is unavailable in the current backend environment.",
                404: "The requested event or record resource was not found.",
                409: "The event key, rules version or generation conflicts with stored state.",
                422: "The API rejected the request. Check IDs, domain/email and field formats.",
                503: "The database or schema is not ready. Check migrations and database status.",
            }
            raise APIError(
                messages.get(response.status_code, "The local API returned an error."),
                response.status_code,
            )
        try:
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Expected an API object")
        except ValueError:
            raise APIError("The local API returned an unreadable response.") from None
        result["http_status"] = response.status_code
        return result

    def get(self, path: str, **params):
        return self.request(
            "GET", path, params={key: value for key, value in params.items() if value is not None}
        )

    def submit(self, payload: dict):
        return self.request("POST", "/v1/events/lead-received", body=payload)
