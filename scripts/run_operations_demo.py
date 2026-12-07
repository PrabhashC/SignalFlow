"""Milestone 2 recovery/diagnostics checks against the running local stack."""

import argparse
import json
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    key = os.environ.get("DEV_API_KEY", "local-demo-only")

    def call(path, body=None, request_key=None):
        headers = {"X-API-Key": key, "Content-Type": "application/json"}
        if request_key:
            headers["Idempotency-Key"] = request_key
        request = Request(
            args.base_url.rstrip("/") + path,
            headers=headers,
            data=json.dumps(body).encode() if body is not None else None,
        )
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def wait(path, expected):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            trace = call(path)
            if trace["status"] == expected:
                return trace
            time.sleep(0.1)
        raise RuntimeError(f"Expected {expected}; inspect worker logs and trace")

    diagnostics = call("/v1/diagnostics")
    assert diagnostics["workers"]["status"] == "observed_active", diagnostics["workers"]
    print("Diagnostics: API/database responding; recent worker heartbeat; mock CRM active")
    body = json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures/demo_lead_events.json").read_text()
    )[0]
    body |= {"external_event_id": f"m2-recovery-{uuid4()}", "demo_failure": "permanent"}
    event = call("/v1/events/lead-received", body)
    failed = wait(event["trace_url"], "failed")
    retry_body = {"expected_generation": failed["generation"], "clear_demo_failure": True}
    retry_path = f"/v1/events/{event['event_id']}/retry"
    request_key = f"demo-recover-{event['event_id']}"
    result = call(retry_path, retry_body, request_key)
    assert call(retry_path, retry_body, request_key) == result
    trace = wait(event["trace_url"], "completed")
    assert trace["actions"][-1]["attempts"] == 2
    print("Terminal demo failure: explicit retry -> completed; request replay was idempotent")
    report = call(f"/v1/events/{event['event_id']}/reconciliation")
    assert all(
        a["mapping_consistent"] and a["acknowledgement_consistent"] for a in report["actions"]
    )
    reconciled = call(
        f"/v1/events/{event['event_id']}/reconcile",
        {"expected_generation": trace["generation"]},
        f"demo-reconcile-{event['event_id']}",
    )
    assert reconciled["repaired"] == 0 and not reconciled["issues"]
    lineage = call(f"/v1/events/{event['event_id']}/lineage")
    assert len(lineage["external_entities"]) == 3
    print("Reconciliation: three verified mappings; no repair or new CRM action needed")
    print("Lineage: source event linked to canonical identities, pinned rules and mock entities")


if __name__ == "__main__":
    main()
