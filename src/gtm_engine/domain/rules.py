import hashlib
import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from gtm_engine.schemas import LeadEvent


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: str = Field(min_length=1, max_length=100)
    supported_countries: tuple[Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")], ...]
    capabilities: tuple[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)], ...
    ]
    owners: tuple[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)], ...
    ]

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()


def load_rules(path: str) -> RuleConfig:
    with Path(path).open("rb") as stream:
        return RuleConfig.model_validate(tomllib.load(stream))


@dataclass(frozen=True)
class Normalized:
    name: str | None
    domain: str | None
    contact_name: str | None
    email: str | None
    interest: str
    country: str | None


def normalize(event: LeadEvent) -> Normalized:
    def clean(value):
        return " ".join(value.split()) if value else None

    return Normalized(
        clean(event.company.name),
        event.company.domain.lower().rstrip(".") if event.company.domain else None,
        clean(event.contact.name),
        event.contact.email.lower() if event.contact.email else None,
        (clean(event.interest) or "").lower(),
        event.country.upper() if event.country else None,
    )


def qualify(
    lead: Normalized, rules: RuleConfig, identity_issues: list[str]
) -> tuple[str, list[str]]:
    if identity_issues:
        return "needs_review", identity_issues
    missing = [key for key in ("domain", "email", "country", "interest") if not getattr(lead, key)]
    if missing:
        return "needs_review", [f"missing_{key}" for key in missing]
    if lead.country not in rules.supported_countries:
        return "rejected", ["country_not_supported"]
    if not any(capability in lead.interest for capability in rules.capabilities):
        return "rejected", ["capability_not_supported"]
    return "qualified", ["supported_country", "capability_match", "submitted_identity_present"]


def route(identity: str, rules: RuleConfig) -> str | None:
    owners = sorted(set(rules.owners))
    if not owners:
        return None
    return owners[int(hashlib.sha256(identity.encode()).hexdigest(), 16) % len(owners)]
