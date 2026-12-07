"""Frozen queue access and the explicit synthetic workflow policy."""

import json
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from gtm_engine.schemas import LeadEvent
from gtm_engine.workflow import audit, ingest

ARTIFACTS = Path("artifacts/leadforge")
SOURCE = "leadforge_mock"
POLICY = "leadforge-model-capacity-mock-v1"


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@lru_cache(maxsize=1)
def load_run(run_id):
    artifact = json.loads((ARTIFACTS / run_id / "artifact.json").read_text())
    expected = artifact.pop("artifact_digest")
    if digest(artifact) != expected or digest(artifact["freeze"]) != run_id:
        raise ValueError("Invalid frozen run")
    return artifact


def current_run():
    run_id = json.loads((ARTIFACTS / "latest.json").read_text())["run_id"]
    if len(run_id) != 64 or any(char not in "0123456789abcdef" for char in run_id):
        raise ValueError("Invalid run identifier")
    return load_run(run_id)


def submit_snapshot(session, rules, artifact, snapshot, scenario):
    """Map source IDs to reserved mock aliases for the workflow acceptance demo."""
    run_id = artifact["run_id"]
    account_alias = digest(snapshot["account_id"])[:24]
    contact_alias = digest(snapshot["contact_id"])[:24]
    domain = f"leadforge-{account_alias}.example"
    review = scenario == "ambiguous" or not snapshot["identity_consistent"]
    event = LeadEvent(
        source=SOURCE,
        external_event_id=f"{run_id}:{snapshot['source_row']}:{scenario}",
        company={"name": snapshot["account"]["company_name"], "domain": None if review else domain},
        contact={"email": None if review else f"{contact_alias}@{domain}"},
        country="US",
        interest="consulting",
        submitted_at=snapshot["score_at"],
        demo_failure="transient_once" if scenario == "retry" else "none",
    )
    event_id, accepted = ingest(session, event, rules)
    if accepted:
        audit(
            session,
            event_id,
            "leadforge_snapshot",
            policy=POLICY,
            scenario=scenario,
            synthetic_workflow_inputs=True,
            run_id=run_id,
            bundle_digest=artifact["freeze"]["bundle_digest"],
            model_version=artifact["freeze"]["model_version"],
            snapshot_digest=digest(snapshot),
            lead_id=snapshot["lead_id"],
            score_at=snapshot["score_at"],
            model_score=snapshot["model_score"],
            model_rank=snapshot["model_rank"],
            rules_rank=snapshot["rules_rank"],
            identity_consistent=snapshot["identity_consistent"],
        )
    return event_id, accepted
