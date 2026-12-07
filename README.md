# GTM Systems Engine

A local GTM operations engineering demo for B2B product and services sellers.
A synthetic inquiry moves from an API through
PostgreSQL, normalization, exact identity matching, versioned qualification rules,
demo owner routing and a durable outbox into a local mock CRM. Decisions and attempts
are traceable. Operator retry/reconciliation APIs, pinned rules, source lineage and
operational diagnostics strengthen the foundation. A local Streamlit control center
submits inquiries and explores the actual API, workflow and mock CRM state. The LeadForge workbench adds point-in-time profiling, ranking, evidence-based recommendations,
approved mock CRM handoffs, and feedback. See the [portfolio case study](docs/case-study.md)
for the reproducible setup, benchmark results, and operating evidence.

## Start here

- [Portfolio case study](docs/case-study.md) covers the workflow, verification, and build decisions.
- [LeadForge benchmark results](docs/leadforge-results.md) includes all eight paired runs.
- [Rebuild the local demo](docs/case-study.md#reproduce-the-demo) regenerates the datasets and models from pinned public synthetic inputs.
- [Saved demo evidence](docs/evidence/) contains benchmark and operational JSON reports.

The application runs locally with a mock CRM and synthetic data.

## Open the local control center

With Docker and Compose v2 running, start the complete local stack including the UI:

```sh
docker compose --profile ui up --build -d
```

Open **http://localhost:8501**. The sidebar provides Overview, Lead intake, Workflows,
Data explorer, Mock CRM and Operations. The UI uses authenticated backend APIs;
it never connects directly to PostgreSQL or runs qualification/routing rules.

Stop the full stack (preserving the database volume):

```sh
docker compose --profile ui down
```

The image/Compose path is documented but unverified in this environment. The native
Streamlit/API/worker processes and interaction tests were exercised successfully.
See the [control center walkthrough](docs/control-center.md).

## Start the backend acceptance demos

Prerequisite: Docker with Compose v2, running locally. No vendor credentials needed.

```sh
docker compose up --build -d
docker compose exec api uv run --frozen python scripts/run_demo.py
docker compose exec api uv run --frozen python scripts/run_operations_demo.py
```

Compose starts PostgreSQL, runs Alembic migrations, then starts the API and a separate
worker process. API documentation: http://localhost:8000/docs. Demo checks:

1. A fixture event is accepted and eventually completes its three mock CRM actions.
2. Replaying it returns `duplicate` and leaves entity/action/receipt counts unchanged.
3. A second event injects one transient task failure, then succeeds on attempt 2.
4. An incomplete event becomes `needs_review`, with no CRM actions.

The script can be rerun; fixed fixture IDs return `duplicate` on subsequent runs.
It prints synthetic operational metrics. Allow up to 30 seconds for each workflow.
The database retains data across restarts.

```sh
docker compose logs api worker migrate
docker compose down
```

`down` stops the stack and preserves its volume. Ports bind only to loopback. This is
a single-organization local demo; do not expose the demo credentials or API publicly.

## Python development

Prerequisites: uv, Python 3.12+ (uv can download it), and a running PostgreSQL 16 server
or Docker for the database. Dependencies and hashes are locked in `uv.lock`.

```sh
cp .env.example .env
uv sync --frozen
docker compose up -d db
uv run --frozen alembic upgrade head
uv run --frozen uvicorn gtm_engine.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

In a second terminal, from the repository root:

```sh
uv run --frozen python -m gtm_engine.worker
```

In a third terminal, open the UI:

```sh
uv run --frozen streamlit run ui/app.py
```

Then visit http://localhost:8501. The native configuration binds to loopback and
disables Streamlit usage telemetry. `API_BASE_URL` defaults to `http://127.0.0.1:8000`;
the development API key is read server-side from `DEV_API_KEY`. The UI accepts only
local HTTP origins (loopback or the Compose service `api`), never arbitrary remote URLs.
Both settings can be placed in `.env`; no key is entered into or shown in the UI.

Use another terminal for `uv run --frozen python scripts/run_demo.py` if desired.

Stop foreground processes with Ctrl-C. Run `uv run --frozen alembic current` to inspect
schema version. API startup does not create tables. Existing Milestone 0 databases
upgrade with `alembic upgrade head`; downgrades drop workflow data and are only for
disposable databases. Run commands from the repository root so the rules path resolves.

## API contract

`/v1/*` endpoints require `X-API-Key`. The local default is `local-demo-only`; set
`DEV_API_KEY` to change it. `/health` and `/ready` are unauthenticated probes.

```sh
curl http://localhost:8000/health
curl http://localhost:8000/ready
curl -X POST http://localhost:8000/v1/events/lead-received \
  -H 'X-API-Key: local-demo-only' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: my-demo-001' \
  -d '{"source":"demo_web_form","external_event_id":"my-demo-001","company":{"name":"Northstar Fabrication","domain":"northstar.example"},"contact":{"name":"Morgan Lee","email":"morgan@northstar.example"},"interest":"industrial automation consulting","country":"US","submitted_at":"2026-11-15T12:00:00Z"}'
```

Returns HTTP 202, for example:

```json
{"event_id":"<uuid>","workflow_id":"<same-uuid>","status":"accepted","trace_url":"/v1/events/<uuid>/trace"}
```

Acceptance means the event is committed, not that CRM actions have completed. Poll:

```sh
curl -H 'X-API-Key: local-demo-only' http://localhost:8000/v1/events/REPLACE_WITH_EVENT_UUID/trace
curl -H 'X-API-Key: local-demo-only' http://localhost:8000/v1/metrics
```

Trace returns `pending`, `awaiting_actions`, `completed`, `needs_review`, `rejected`
or `failed`, plus decision reasons, rule version/digest, demo owner, ordered audit
steps and action attempts/status/receipts. It omits raw payloads, names and emails.
Review decisions are visible in Workflows; a human approval/resolution flow is not implemented.

The authoritative event identity is `(source, external_event_id)`. `Idempotency-Key`
is optional and, if provided, must equal `external_event_id`. An identical validated
payload returns HTTP 200 `duplicate` with the original IDs. A changed payload under
the same key returns HTTP 409. Different events about the same exact domain/email
reuse canonical records; each qualified inquiry gets its own follow-up task.

HTTP 422 reports malformed JSON, missing event identifiers, unknown fields, invalid
domain/email or timezone-free timestamps, without echoing submitted values. Company,
contact, interest and country may be missing: these are accepted for review rather
than fabricated. HTTP 401 means missing/incorrect API key; 404 means unknown event;
503 means database unavailable. `/ready` also returns 503 for the wrong/missing schema.

`demo_failure` accepts `none` (default), `transient_once` or `permanent`. This synthetic
fault injection applies only to the mock follow-up task. Permanent/exhausted failures
are terminal and visible in traces; earlier successful mock writes are not undone.

## Rules and operational behavior

`config/demo_rules.toml` defines supported countries, capability phrases and demo
owners. Every new accepted workflow pins the rule version, SHA-256 digest and full
snapshot. Rules are registered by digest; reusing a version with changed content is
rejected. Bump the version and restart both API and worker to load changes. Already
queued work keeps its accepted snapshot. Legacy queued events without snapshots pin
the worker rules on their first successful evaluation. Qualification is deterministic and
based only on submitted data; it is not verified commercial qualification.

- Domain and email matching is exact after deterministic normalization; no fuzzy
  merge, DNS verification, enrichment or invented identity.
- Name-only companies and conflicting contact/company identities go to review.
- An empty owner list causes review. Routing uses a stable domain hash over sorted owners.
- Workers use PostgreSQL row locks with `SKIP LOCKED`; ordered advisory locks prevent
  concurrent canonical-identity creation races.
- Decisions and outbox actions commit together. Actions run in company/contact/task
  order, with bounded exponential backoff. Permanent failure cancels dependent actions.
- Mock CRM records/receipts commit independently of local acknowledgements. Stable
  action/entity keys prevent duplicate effects after a crash. This demonstrates
  at-least-once processing with idempotent effects, not general exactly-once delivery.

## Configuration

See `.env.example`. Only `APP_ENV=demo` or `test`, mock CRM/AI providers and
`ALLOW_EXTERNAL_WRITES=false` are accepted. Secrets stay in environment variables.
`DATABASE_URL` must use `postgresql+psycopg`. The local demo key is not a vendor API key.

Worker defaults: `RETRY_BASE_SECONDS=1`, `MAX_ATTEMPTS=3`, `WORKER_POLL_SECONDS=0.25`. Heartbeats default to `WORKER_HEARTBEAT_SECONDS=2`.
Backoff caps at 60 seconds. `RULES_PATH` defaults to `config/demo_rules.toml`.
Compose sets its own internal database URL and otherwise uses application defaults;
it does not automatically pass `.env` values into containers. To change settings,
add explicit environment overrides to both relevant Compose services. If changing
the API key, pass the same key to the demo script.

## Tests

```sh
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen pytest
```

Without `TEST_DATABASE_URL`, PostgreSQL tests skip. To run the complete suite:

```sh
docker compose up -d db
TEST_DATABASE_URL=postgresql+psycopg://gtm:gtm_local_demo@localhost:5432/gtm uv run --frozen pytest
```

The test role needs CREATE DATABASE permission. Each integration test creates and
removes its own randomly named database, leaving the supplied database untouched.
Tests cover clean migration round trips, schema agreement, constraints, concurrent
duplicate submissions/workers, exact identity matching, all decision paths, atomic
planning rollback, replay, transient/permanent/exhausted failure, action ordering,
crash after external commit, and sanitized trace/auth/validation behavior.

Current results: **69 passed** on temporary PostgreSQL 16.2, and both separate-process
API/worker demos plus Streamlit-to-API interaction checks passed. Docker images/Compose remain unexecuted here;
Compose targets PostgreSQL 16.6. See [verification](docs/verification.md).

## Limits and next step

Use synthetic data only. Mock CRM tables share PostgreSQL but use independent
transactions and have no foreign keys into the workflow: this simulates an external
commit boundary, not a real CRM API or network outage. Mock canonical CRM snapshots
are first-write wins. Name changes, contact moves and CRM reconciliation require
explicit future policies. Terminal failures have explicit, authenticated demo retry/reconciliation APIs;
the UI exposes read-only operations and scenario intake, while recovery mutations remain API controls. The worker holds row locks during the bounded local adapter call; a real
HTTP adapter needs timeouts, leases and reconciliation. No high-throughput or
multi-tenant claim is made, and retention/deletion controls are not implemented.

Milestone 4 adds the [LeadForge prioritization demo](docs/demo.md#milestone-4-leadforge).
Milestone 5 compares [scoring timing and review capacity](docs/leadforge-timing.md).
Milestone 6 extends the experiment to [eight paired seed runs](docs/demo.md#milestone-6-paired-report).
Milestone 7 can evaluate a test CRM adapter or bounded AI when the demo identifies a concrete need.
See [architecture](docs/architecture.md),
[decisions](docs/decisions/0002-durable-workflow.md) and [measurement plan](docs/measurement-plan.md).

## Milestone 2 operator APIs

All endpoints below require `X-API-Key`. Reads are available in demo/test; mutations
are restricted to `APP_ENV=demo` and must stay local. This development key does not
represent production user authentication or role-based authorization.

| Endpoint | Purpose |
|---|---|
| `GET /v1/diagnostics?window_seconds=3600` | Current backlog/failures/review counts, recent completion throughput/latency percentiles, retry and replay counters, worker heartbeat freshness, adapter/rules metadata. |
| `GET /v1/workflows?limit=25&offset=0` | Bounded, paginated workflow summaries. |
| `GET /v1/rulesets?limit=25&offset=0` | Registered rule versions/digests and API's configured active digest. |
| `GET /v1/events/{id}/lineage` | Source metadata, canonical IDs/first-seen events and typed external mappings; no raw payload or contact email. |
| `GET /v1/events/{id}/reconciliation` | Read-only comparison of local actions/mappings against mock receipts and objects. |
| `POST /v1/events/{id}/retry` | Requeue failed work with stable action keys and fresh bounded retry budgets. |
| `POST /v1/events/{id}/reconcile` | Repair local acknowledgements/mappings from verified mock evidence; never execute a CRM action. |

Operator mutations require an `Idempotency-Key` (1–128 characters) identifying the
**operator request**, plus `expected_generation` from the event trace. Repeating the
same key/body returns the original result. Reusing the key for another body or using
a stale generation returns 409. A different key cannot concurrently retry the same
generation twice. Successful operator operations increment generation. This is separate
from the ingestion endpoint's source/event key contract.

```sh
curl -X POST http://localhost:8000/v1/events/REPLACE_WITH_EVENT_UUID/retry \
  -H 'X-API-Key: local-demo-only' -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: operator-retry-001' \
  -d '{"expected_generation":0,"clear_demo_failure":true}'
curl -X POST http://localhost:8000/v1/events/REPLACE_WITH_EVENT_UUID/reconcile \
  -H 'X-API-Key: local-demo-only' -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: operator-reconcile-001' \
  -d '{"expected_generation":1}'
```

Retry only accepts failed workflows. It preserves completed actions, event payload,
rule snapshot, canonical IDs, action keys and lifetime attempt counts; only failed or
cancelled actions get a fresh per-cycle budget. `clear_demo_failure` explicitly clears
injected faults on retryable **outbox payloads**, leaving source evidence unchanged.
It defaults to false. Review/rejected/completed workflows cannot be requalified through
this endpoint. A mismatch where every action is already acknowledged requires
reconciliation/manual investigation, not blind re-execution.

Reconciliation requires agreement between the mock receipt, mock object, kind and
stable external identity. It repairs missing/wrong local mappings or acknowledgements.
Missing or conflicting external evidence flags the workflow as failed for investigation;
it does not recreate remote objects. Repairs are local to the selected workflow, with
canonical mapping repairs shared by workflows using the same entity. There is no
scheduled global reconciliation job or automatic re-evaluation of historical decisions.

Diagnostics use real SQL counts, not fixture totals. A recent heartbeat is labeled
`observed_active`; its absence is `not_observed_recently`, not proof of worker death.
Replay counters start with this migration. Attempt counters exclude transactions
rolled back by a process crash; audit/receipt evidence helps diagnose those gaps.
`provider_cost_usd` is explicitly zero for the mock and excludes infrastructure/labor.

## Synthetic reliability benchmark

The benchmark creates and removes its own random database. It needs a PostgreSQL
role with CREATE DATABASE permission and the development dependencies from `uv sync`.
It does not touch the database supplied in `TEST_DATABASE_URL`.

```sh
TEST_DATABASE_URL=postgresql+psycopg://gtm:gtm_local_demo@localhost:5432/gtm uv run --frozen python scripts/benchmark.py --events 40 --workers 4 --output /tmp/gtm-benchmark.json
```

The recorded [benchmark](docs/benchmarks/milestone2.json) covers 40 unique synthetic
events, 40 replay requests, 4 worker threads, transient task failures and one explicit
operator recovery. Its FastAPI transport is in-process; it is not a network/container
capacity test. See [measurement notes](docs/measurement-plan.md) for values and limits.

## Control center record APIs

`GET /v1/catalog` describes the read-only collections. `GET /v1/records/{resource}`
accepts `limit` (1–100), `offset` (0–1,000,000) and an optional `event_id` filter.
Results include actual records, total, page bounds and `has_more`. Resources are
explicitly allowlisted, never interpreted as arbitrary SQL tables. Both endpoints
require `X-API-Key`; there are no record-edit endpoints.

Collections include source metadata, canonical companies/contacts, workflow state,
audit steps, outbox actions, mappings, mock objects/receipts and rule metadata.
Qualifications and ownership assignments are labeled projections of persisted
`workflow_runs` fields, not separate tables. Signals/opportunities are explicitly
unimplemented. Raw JSON payloads/credentials are omitted and contact names/emails
redacted. Mock CRM fields come from its actual stored objects, not UI-only fixtures.

The UI's preset form and exact replay button use the existing ingestion endpoint.
A reachability/schema error produces a visible error or disabled form, with no fake
metrics. Presets are enabled only when the backend reports local demo mode; backend
fault injection also rejects non-demo environments. Refresh is manual, so a transition
may occur between refreshes; persisted retry/audit evidence remains visible in traces.
No real customer data, public hosting, external discovery, AI features or outreach
were added. Browser visual QA is unverified because the browser automation host was
unavailable; the UI HTTP endpoints and Streamlit AppTest interactions were verified.
