"""Acceptance checks against the running local API and worker; synthetic data only."""

import argparse
import json
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen

COUNTS = ("events", "organizations", "contacts", "actions", "mock_records", "mock_receipts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    key = os.environ.get("DEV_API_KEY", "local-demo-only")

    def call(path, payload=None):
        request = Request(
            args.base_url.rstrip("/") + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"X-API-Key": key, "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def wait(path):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            trace = call(path)
            if trace["status"] in {"completed", "needs_review", "rejected", "failed"}:
                return trace
            time.sleep(0.1)
        raise RuntimeError("Timed out: inspect worker logs and event trace")

    assert call("/ready")["status"] == "ready"
    fixtures = json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures/demo_lead_events.json").read_text()
    )
    accepted = call("/v1/events/lead-received", fixtures[0])
    trace = wait(accepted["trace_url"])
    assert trace["status"] == "completed", trace
    print(f"Normal lead: {accepted['status']} -> completed; event={trace['event_id']}")
    before = call("/v1/metrics")
    replay = call("/v1/events/lead-received", fixtures[0])
    assert replay["status"] == "duplicate"
    after = call("/v1/metrics")
    assert {k: before[k] for k in COUNTS} == {k: after[k] for k in COUNTS}
    print("Replay: duplicate; logical counts unchanged")
    retry = call("/v1/events/lead-received", fixtures[1])
    trace = wait(retry["trace_url"])
    assert trace["status"] == "completed", trace
    assert any(step["step"] == "action_retry" for step in trace["steps"])
    assert trace["actions"][-1]["attempts"] == 2
    print("Injected transient failure: retry -> completed; task attempts=2")
    review = call("/v1/events/lead-received", fixtures[2])
    trace = wait(review["trace_url"])
    assert trace["status"] == "needs_review" and not trace["actions"], trace
    print("Incomplete lead: needs_review; no CRM actions")
    print("Synthetic demo metrics: " + json.dumps(call("/v1/metrics"), sort_keys=True))


if __name__ == "__main__":
    main()
