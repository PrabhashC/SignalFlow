import hashlib

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from gtm_engine.domain.rules import Normalized
from gtm_engine.models import Contact, Organization


def resolve(session: Session, lead: Normalized, event_id):
    # Ordered transaction-scoped advisory locks cover absent-row races as well as updates.
    for key in sorted(
        filter(
            None,
            [
                f"domain:{lead.domain}" if lead.domain else None,
                f"email:{lead.email}" if lead.email else None,
            ],
        )
    ):
        lock_id = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], signed=True)
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_id})
    issues = []
    org = None
    person = None
    if lead.domain:
        org = session.scalar(select(Organization).where(Organization.domain == lead.domain))
    elif lead.name:
        issues.append("unverified_name_only_organization")
    if lead.email:
        person = session.scalar(select(Contact).where(Contact.email == lead.email))
        if person and (not org or person.organization_id != org.id):
            return org, None, ["contact_organization_conflict"]
    if lead.domain and not org:
        org = Organization(name=lead.name, domain=lead.domain, source_event_id=event_id)
        session.add(org)
        session.flush()
    if lead.email and org and not person:
        person = Contact(
            name=lead.contact_name,
            email=lead.email,
            organization_id=org.id,
            source_event_id=event_id,
        )
        session.add(person)
        session.flush()
    return org, person, issues
