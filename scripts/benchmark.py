"""Synthetic local API/service benchmark in a new disposable PostgreSQL database."""

import argparse
import json
import logging
import os
import platform
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from gtm_engine.config import Settings
from gtm_engine.connectors.crm_mock import MockCRM
from gtm_engine.db import build_engine
from gtm_engine.domain.rules import load_rules
from gtm_engine.main import create_app
from gtm_engine.models import SourceEvent, WorkflowRun
from gtm_engine.worker import process_action, process_event

HEADERS = {"X-API-Key": "local-demo-only"}


def percentile(values, probability):
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def run_benchmark(settings, engine, size: int, workers: int) -> dict:
    rules = load_rules(settings.rules_path)
    fixture = json.loads(Path("fixtures/demo_lead_events.json").read_text())[0]
    payloads = []
    for index in range(size):
        domain = f"company-{index // 2}.example"
        payloads.append(
            fixture
            | {
                "external_event_id": f"benchmark-{index}",
                "company": {"name": f"Synthetic Company {index // 2}", "domain": domain},
                "contact": {"name": "Synthetic Contact", "email": f"contact@{domain}"},
                "demo_failure": "permanent"
                if index == size - 1
                else ("transient_once" if index % 10 == 0 else "none"),
            }
        )
    started = time.perf_counter()
    with TestClient(create_app(settings)) as client:

        def submit(payload):
            response = client.post("/v1/events/lead-received", json=payload, headers=HEADERS)
            assert response.status_code == 202, response.text
            return response.json()["event_id"]

        with ThreadPoolExecutor(max_workers=workers) as pool:
            ids = list(pool.map(submit, payloads))
            duplicates = list(
                pool.map(
                    lambda body: client.post(
                        "/v1/events/lead-received", json=body, headers=HEADERS
                    ),
                    payloads,
                )
            )
        assert all(response.status_code == 200 for response in duplicates)
        ingested_at = time.perf_counter()
        deadline = time.monotonic() + 60

        def work():
            crm = MockCRM(engine)
            while time.monotonic() < deadline:
                event = process_event(engine, settings, rules)
                action = process_action(engine, settings, crm)
                if not event and not action:
                    with Session(engine) as session:
                        states = session.scalars(select(WorkflowRun.status)).all()
                    if all(state in {"completed", "failed"} for state in states):
                        return
                    time.sleep(0.005)
            raise RuntimeError("Benchmark processing deadline exceeded")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(lambda _: work(), range(workers)))
        initial_end = time.perf_counter()
        initial = client.get("/v1/metrics", headers=HEADERS).json()
        assert initial["workflows_by_status"] == {"completed": size - 1, "failed": 1}
        recovery_start = time.perf_counter()
        retry = client.post(
            f"/v1/events/{ids[-1]}/retry",
            json={
                "expected_generation": 0,
                "clear_demo_failure": True,
            },
            headers={**HEADERS, "Idempotency-Key": "benchmark-retry"},
        )
        assert retry.status_code == 200, retry.text
        work()
        elapsed = time.perf_counter() - started
        recovery = time.perf_counter() - recovery_start
        metrics = client.get("/v1/metrics", headers=HEADERS).json()
        assert metrics["workflows_by_status"] == {"completed": size}
        expected_records = 2 * ((size + 1) // 2) + size
        assert metrics["events"] == metrics["duplicate_submissions"] == size
        assert metrics["mock_records"] == expected_records
        assert metrics["actions"] == metrics["mock_receipts"] == 3 * size
        with Session(engine) as session:
            times = session.execute(
                select(WorkflowRun.finished_at, SourceEvent.received_at).join(
                    SourceEvent, SourceEvent.id == WorkflowRun.id
                )
            ).all()
        latencies = [(finished - received).total_seconds() for finished, received in times]
        with engine.connect() as connection:
            postgres_version = connection.exec_driver_sql("SHOW server_version").scalar()
        return {
            "evidence": "synthetic_local_engineering_benchmark",
            "measured_at": datetime.now(UTC).isoformat(),
            "transport": "FastAPI TestClient in-process; worker service calls in threads",
            "runtime": platform.python_version(),
            "os": platform.system(),
            "architecture": platform.machine(),
            "logical_cpus": os.cpu_count(),
            "postgres_version": postgres_version,
            "rules_digest": rules.digest,
            "unique_events": size,
            "duplicate_submissions": size,
            "workers": workers,
            "elapsed_seconds": elapsed,
            "ingestion_and_replay_seconds": ingested_at - started,
            "initial_processing_seconds": initial_end - ingested_at,
            "completed_events_per_second_including_ingestion_replay_recovery": size / elapsed,
            "completion_latency_seconds": {
                "mean": mean(latencies),
                "p50": percentile(latencies, 0.5),
                "p95": percentile(latencies, 0.95),
            },
            "logical_duplicate_events": metrics["events"] - size,
            "logical_duplicate_crm_records": metrics["mock_records"] - expected_records,
            "successful_final_workflows": size,
            "workflow_completion_rate": 1.0,
            "initial_permanent_failures": 1,
            "operator_recovery_seconds": recovery,
            "operator_retry_requests": 1,
            "provider_cost_usd": 0,
            "provider_cost_per_processed_record_usd": 0,
            "cost_exclusions": ["compute", "storage", "engineering labor"],
            "limitations": [
                "small synthetic sample",
                "single machine",
                "no real CRM network",
                "threaded services, not separate worker processes",
                "not a production SLA",
            ],
            "metrics": metrics,
        }


def main():
    for name in ("httpx", "gtm_engine", "alembic"):
        logging.getLogger(name).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=40)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 2 <= args.events <= 1000 or not 1 <= args.workers <= 8:
        parser.error("Use 2–1000 events and 1–8 workers")
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        parser.error("Set TEST_DATABASE_URL to PostgreSQL with CREATE DATABASE permission")
    name = "gtm_bench_" + uuid4().hex
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
    db_url = make_url(url).set(database=name).render_as_string(hide_password=False)
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    settings = Settings(
        _env_file=None,
        database_url=db_url,
        retry_base_seconds=0.01,
        dev_api_key="local-demo-only",
        app_env="demo",
    )
    engine = build_engine(settings)
    try:
        command.upgrade(Config("alembic.ini"), "head")
        report = run_benchmark(settings, engine, args.events, args.workers)
        rendered = json.dumps(report, indent=2, sort_keys=True)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n")
        print(rendered)
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
        admin.dispose()
        if old_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_url


if __name__ == "__main__":
    main()
