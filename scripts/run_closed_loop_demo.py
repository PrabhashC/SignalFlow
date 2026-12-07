"""Replay pinned local feedback and recovery scenarios in a disposable database."""

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from gtm_engine.config import Settings
from gtm_engine.connectors.crm_mock import MockCRM
from gtm_engine.local_runtime import local_database
from gtm_engine.main import create_app
from gtm_engine.worker import process_action

BASE = "/v1/leadforge"


def play(client: TestClient, settings: Settings, fixture: dict):
    def get(path, **params):
        response = client.get(BASE + path, params=params)
        response.raise_for_status()
        return response.json()

    def post(path, body):
        response = client.post(BASE + path, json=body)
        response.raise_for_status()
        return response.json()

    policy = {key: fixture[key] for key in ("cohort", "day", "budget")}
    queue_before = get("/workbench/queue", **policy)
    leads = fixture["leads_by_model_rank"]
    assert leads == [
        row["lead_id"]
        for row in sorted(queue_before["items"], key=lambda row: row["model_rank"])[:3]
    ]
    profiles = {
        lead: get("/profile", dataset=fixture["dataset"], lead_id=lead, day=fixture["day"])
        for lead in leads
    }
    assert all(
        profile["dataset_fingerprint"] == fixture["dataset_fingerprint"]
        for profile in profiles.values()
    )

    def select(lead, action="select", replaces=None):
        return post(
            "/workbench/decisions",
            {
                **policy,
                "request_id": str(uuid4()),
                "lead_id": lead,
                "method": "model",
                "action": action,
                "reason": "Pinned closed-loop demo review",
                "snapshot_id": profiles[lead]["snapshot_id"],
                "replaces_id": replaces,
            },
        )

    def propose(reference):
        return post(
            "/recommendations",
            {
                "review_id": reference["id"],
                "snapshot_id": reference["snapshot_id"],
            },
        )

    def disposition(proposal, decision):
        return post(
            f"/recommendations/{proposal['id']}/dispositions",
            {
                "decision": decision,
                "reason": "Pinned closed-loop demo disposition",
                "revision": proposal["revision"],
                "payload_digest": proposal["payload_digest"],
            },
        )

    selected = select(leads[0])
    first = propose(selected)
    approval = disposition(first, "approve")
    second = select(leads[1])
    rejected = disposition(propose(second), "reject")
    select(leads[2], "override", second["id"])
    assert rejected["status"] == "rejected"
    endpoint = f"/handoffs/{first['id']}"
    request = {
        "revision": approval["revision"],
        "payload_digest": approval["payload_digest"],
        "demo_failure": "transient_once",
    }
    start = post(endpoint, request)
    engine = client.app.state.engine
    crm = MockCRM(engine)
    assert process_action(engine, settings, crm)
    assert get(endpoint)["handoff"]["delivery"] == "retry"
    sleep(settings.retry_base_seconds + 0.01)
    assert process_action(engine, settings, crm)
    assert get(endpoint)["handoff"]["delivery"] == "succeeded"
    assert post(endpoint, request)["duplicate"]

    feedback = {
        "request_id": str(uuid4()),
        "outcome": "useful",
        "note": "Cited engagement clarified the review.",
    }
    feedback_path = f"/feedback/{first['id']}"
    first_received = post(feedback_path, feedback)
    assert not first_received["duplicate"]
    assert post(feedback_path, feedback)["duplicate"]

    # Record an older observation after the newer one without modifying either.
    trace = client.get(start["trace_url"]).json()
    observed = next(item["at"] for item in trace["steps"] if item["step"] == "action_succeeded")
    post(
        feedback_path,
        {
            **feedback,
            "request_id": str(uuid4()),
            "outcome": "needs_changes",
            "note": "Contact details still need verification.",
            "observed_at": observed,
        },
    )
    assert get("/evaluation")["counts"]["incomplete_delivered_tasks"] == 1
    assert post(endpoint + "/complete", {"reason": "Mock review completed"})["task"] == "completed"
    report = get("/evaluation")
    assert report["counts"] == fixture["expected_counts"]
    assert report["rates"] == {
        "approval": {"numerator": 1, "denominator": 2},
        "override": {"numerator": 1, "denominator": 3},
        "completion": {"numerator": 1, "denominator": 1},
        "duplicate_prevention": {"numerator": 1, "denominator": 2},
        "delivery": {"numerator": 1, "denominator": 1},
        "retry": {"numerator": 1, "denominator": 1},
    }
    assert get("/workbench/queue", **policy) == queue_before
    assert propose(selected) == approval
    for lead, original in profiles.items():
        assert (
            get("/profile", dataset=fixture["dataset"], lead_id=lead, day=fixture["day"])
            == original
        )
    trace = get(feedback_path)
    assert len(trace["feedback"]) == 2
    timestamps = [datetime.fromisoformat(event["observed_at"]) for event in trace["feedback"]]
    assert timestamps == sorted(timestamps)
    saved = get("/paired-report")
    return {
        "fixture": fixture,
        "workflow": report,
        "trails": [trace, get(f"/feedback/{rejected['id']}")],
        "saved_benchmark": saved["row"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("artifacts/closed-loop-demo/report.json")
    )
    args = parser.parse_args()
    fixture = json.loads(Path("fixtures/closed_loop_demo.json").read_text())
    with (
        TemporaryDirectory(prefix="sf-closed-loop-") as root,
        local_database(Path(root) / "pg") as url,
    ):
        os.environ["DATABASE_URL"] = url
        command.upgrade(Config("alembic.ini"), "head")
        settings = Settings(_env_file=None, retry_base_seconds=0.05)
        with TestClient(
            create_app(settings), headers={"X-API-Key": settings.dev_api_key.get_secret_value()}
        ) as client:
            result = play(client, settings, fixture)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"Verified closed-loop demo report: {args.output}")


if __name__ == "__main__":
    main()
