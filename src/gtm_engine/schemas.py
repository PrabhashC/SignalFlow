import re
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Company(Contract):
    name: Text | None = None
    domain: Text | None = None

    @field_validator("domain")
    @classmethod
    def domain_format(cls, value: str | None) -> str | None:
        original = value
        if value is not None:
            value = value.lower().rstrip(".")
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}", value):
                raise ValueError("Expected a domain, without URL or path")
            if any(
                not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
                for label in value.split(".")
            ):
                raise ValueError("Invalid domain labels")
        return original


class Contact(Contract):
    name: Text | None = None
    email: Text | None = None

    @field_validator("email")
    @classmethod
    def email_format(cls, value: str | None) -> str | None:
        if value is not None:
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
                raise ValueError("Invalid email")
        return value


class LeadEvent(Contract):
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    external_event_id: Text
    company: Company = Field(default_factory=Company)
    contact: Contact = Field(default_factory=Contact)
    interest: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = (
        None
    )
    country: Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{2}$")] | None = None
    submitted_at: AwareDatetime
    # Explicit synthetic-only fault injection; affects the follow-up task only.
    demo_failure: Literal["none", "transient_once", "permanent"] = "none"


class RetryRequest(Contract):
    expected_generation: int = Field(ge=0)
    clear_demo_failure: bool = False


class ReconcileRequest(Contract):
    expected_generation: int = Field(ge=0)
