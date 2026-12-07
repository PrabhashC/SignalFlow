from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["demo", "test"] = "demo"
    crm_provider: Literal["mock"] = "mock"
    ai_provider: Literal["mock"] = "mock"
    allow_external_writes: Literal[False] = False
    rules_path: str = "config/demo_rules.toml"
    dev_api_key: SecretStr = SecretStr("local-demo-only")
    retry_base_seconds: float = Field(default=1.0, gt=0, le=60)
    max_attempts: int = Field(default=3, ge=1, le=10)
    worker_heartbeat_seconds: float = Field(default=2.0, gt=0, le=30)
    worker_poll_seconds: float = Field(default=0.25, gt=0, le=10)
    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://gtm:gtm_local_demo@localhost:5432/gtm"
    )

    @field_validator("database_url")
    @classmethod
    def require_postgres(cls, value: SecretStr) -> SecretStr:
        if make_url(value.get_secret_value()).drivername != "postgresql+psycopg":
            raise ValueError("DATABASE_URL must use postgresql+psycopg")
        return value
