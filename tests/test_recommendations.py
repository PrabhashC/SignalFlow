import pytest

from gtm_engine.prioritization.recommendations import (
    Payload,
    RecommendationConflict,
    recommend,
    validate_evidence,
)


def example_snapshot(with_engagement=True):
    at = "2025-01-01T00:00:00+00:00"
    cutoff = "2025-01-14T00:00:00+00:00"

    def record(reference, source, when=at):
        return {"reference": reference, "source": source, "source_at": when, "available_at": when}

    records = [
        record("at-cutoff", "tables/touches.parquet", cutoff),
        {**record("future", "tables/touches.parquet"), "available_at": "2025-01-15T00:00:00+00:00"},
    ]
    return {
        "snapshot_id": "snapshot",
        "cutoff_at": cutoff,
        "lead": record("lead", "tables/leads.parquet"),
        "account": record("account", "tables/accounts.parquet"),
        "contact": record("contact", "tables/contacts.parquet"),
        "missing_fields": ["contact.email"],
        "engagement": {"touches": records if with_engagement else []},
    }


def test_cutoff_and_fabricated_evidence():
    snapshot = example_snapshot()
    proposal, source = recommend(snapshot)
    assert source == "deterministic"
    assert proposal.payload.evidence_refs == ["at-cutoff"]
    for reference in ("future", "fabricated"):
        draft = {**proposal.payload.model_dump(), "evidence_refs": [reference]}
        with pytest.raises(RecommendationConflict):
            validate_evidence(Payload.model_validate(draft), snapshot)


def test_insufficient_evidence_requests_review_not_follow_up():
    draft, _ = recommend(example_snapshot(with_engagement=False))
    assert draft.payload.action == "request_missing_information"
    assert draft.payload.evidence_refs == ["lead"]
    assert draft.missing_information == ["contact.email"]


@pytest.mark.parametrize("problem", ["timeout", "unavailable", "malformed", "unsupported"])
def test_optional_provider_falls_back(problem):
    snapshot = example_snapshot()
    expected, _ = recommend(snapshot)

    def provider(_):
        if problem == "timeout":
            raise TimeoutError()
        if problem == "unavailable":
            raise ConnectionError()
        if problem == "malformed":
            return {"payload": {"action": "send_email"}}
        return {**expected.model_dump(), "rationale": "A purchase is guaranteed"}

    draft, source = recommend(snapshot, provider)
    assert source == "deterministic fallback"
    assert draft == expected
