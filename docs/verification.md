# Milestone 3 verification — 2026-11-18

Python 3.12.16, Streamlit 1.67.0, temporary PostgreSQL 16.2 on macOS arm64.
The UI uses the existing API/worker; no schema migration or external service was added.

- **69 tests passed**, no skipped tests.
- Ruff lint/formatting passed; dependency updates are locked in `uv.lock`.
- Streamlit AppTest drove actual widgets through an HTTP-client adapter to real
  FastAPI handlers and isolated PostgreSQL: empty state, accepted/pending/completed,
  replay with unchanged counts, persisted decision/mapping exploration, needs-review,
  observed transient retry and second-attempt success, and operations metrics.
- API tests verified allowlisted read-only collections, event scoping, pagination,
  authenticated access, unknown-resource rejection, omitted source JSON/credentials,
  contact redaction, explicit projection/unimplemented models and non-demo fault gating.
- Client/UI tests exercised local-origin restrictions, secret-safe errors, intake
  headers/body preservation and unavailable-backend behavior with no invented metrics.
- Separate native API, worker and Streamlit processes started successfully. UI root
  and `/_stcore/health` returned HTTP 200. A live HTTP AppTest interaction submitted
  an inquiry, observed completion/replay, and rendered workflow/data/mock/operations
  views without a mocked HTTP transport. Additional live scenarios exercised
  missing evidence and transient retry (preview backoff 5 seconds for observation).
- Both existing API/worker acceptance demo scripts passed again against a separate
  temporary stack. Historical Milestone 2 benchmark results were preserved.

**Unverified:** browser pixel/layout QA and screenshots. Attempting the supported
browser tool returned "The browser access host is unavailable". No alternative browser
automation was installed or used. Streamlit's test harness is interaction evidence,
not a visual browser screenshot. Docker/Compose startup remains unexecuted because
Docker is unavailable here; native verification used PostgreSQL 16.2 rather than
Compose's 16.6 image. A short UI walkthrough is in `docs/control-center.md`.

The upstream Starlette/httpx TestClient deprecation warning remains. An initial cold
UI test exceeded a 10-second harness limit; UI tests now allow 30 seconds for startup,
and the final suite passed. Streamlit's bare-mode context warning can appear in the
AppTest harness. No real CRM, public hosting, LLM call, outreach or real data was used.

## Historical Milestone 2 report

# Milestone 2 verification — 2026-11-18

Python 3.12.16, temporary PostgreSQL 16.2 on macOS arm64. Reused the verification-only
pgserver binary installation under `/private/tmp`; no new runtime dependency or
external service was added. Each integration test/benchmark created its own random
database; the temporary cluster and API/worker subprocesses were stopped afterward.

- **52 tests passed**, no skipped tests, 4.22 seconds in the final recorded run.
- Ruff lint and formatting passed.
- Clean migration round trips and schema comparison passed. A populated Milestone 1
  migration test verified preservation of decisions/attempts/snapshots and safe mapping
  metadata backfill without inventing verification timestamps.
- Concurrent operator request replays returned the original result; distinct keys for
  the same generation caused one accepted mutation and seven conflicts. Concurrent
  reconciliation/worker dispatch remained safe. Held inbox/workflow row locks did not
  prevent unrelated work from progressing.
- Lifetime and per-cycle attempts, stable action keys, original fault-bearing source
  payloads and pinned rules were preserved through terminal retry.
- Reconciliation recovered a committed mock receipt without dispatching another CRM
  action, repaired missing/corrupt mapping metadata, and flagged missing/mismatched
  remote evidence or mapping identity conflicts instead of inventing success.
- Rules accepted at ingestion survived a changed worker/API configuration. Reused
  version labels with changed content were rejected; new versions were registered.
- Auth/demo gating, bounded queries, lineage privacy, backlog/replay counters and
  heartbeat freshness/staleness were exercised.
- Both scripts passed against a real HTTP API and a separate worker subprocess:
  `scripts/run_demo.py` and `scripts/run_operations_demo.py`.
- The isolated 40-event/40-replay/4-thread benchmark completed all events, including
  four transient retries and one explicit permanent-failure recovery. The raw artifact
  is `docs/benchmarks/milestone2.json`; values/limits are in `docs/measurement-plan.md`.

The upstream Starlette/httpx TestClient deprecation warning remains; no failing test
or runtime error was observed. Docker image build/Compose startup are still unverified
because Docker is unavailable here. Compose's PostgreSQL 16.6 image differs from the
16.2 verification binary. Mock CRM and workflow state share PostgreSQL, with independent
transactions; real remote CRM behavior, production access controls and financial ROI
remain outside this verification.

## Historical Milestone 1 report

# Milestone 1 verification — 2026-11-17

Executed on Python 3.12.16/macOS arm64 with temporary PostgreSQL **16.2** binaries
from pgserver 0.1.4. The verification-only package was downloaded into `/private/tmp`;
it is not an application dependency and does not replace the Compose configuration.
The temporary server used a local Unix socket and was stopped after verification.

- Full pytest suite: **38 passed**, no skipped tests (3.97 seconds in the recorded run).
- Clean migrations upgrade/downgrade/upgrade and Alembic schema comparison passed.
- Concurrency tests: 16 simultaneous duplicate API submissions produced one event;
  four workers produced three logical CRM actions/receipts. Eight distinct events
  sharing exact identities produced one organization/contact and eight follow-up tasks.
- Planning failure rolled back canonical data and actions, then recovered safely.
- Transient failure retried successfully; permanent and exhausted failures became
  terminal. Dependent actions were cancelled when their predecessor failed.
- Crash after mock CRM commit and before local acknowledgement recovered with one
  object/receipt per logical action. Trace/error output omitted submitted PII and
  exception text; authentication and malformed input tests passed.
- Started a real HTTP API and a separate worker subprocess; ran `scripts/run_demo.py`.
  Accepted → completed, duplicate replay with unchanged counts, transient task retry
  → completed with two attempts, incomplete lead → needs_review without CRM actions.
- Demo totals: 3 events, 2 organizations, 2 contacts, 6 successful actions, 6 mock
  records, 6 receipts, 7 acknowledged attempts; 2 completed and 1 review workflow.
  These are synthetic correctness observations, not business results or benchmarks.

One upstream Starlette warning remains: the httpx-based TestClient is deprecated.
Tests still pass; no runtime failure was observed. The earlier Alembic path separator
warning was resolved by specifying `path_separator = os`.

Docker is not installed here: container image builds and Compose startup are **not
verified**. Compose specifies PostgreSQL 16.6; execution here was on 16.2. The mock CRM
shares PostgreSQL with local workflow state but uses independent transactions; no
real CRM or independently failing remote service was tested.

## Historical Milestone 0 report

# Milestone 0 verification — 2026-11-17

Environment: macOS arm64. Downloaded Python 3.12.16 using uv; dependencies resolved
and locked in `uv.lock`. No Docker, PostgreSQL server or psql executable was found.

Executed:

- `.venv/bin/pytest -q`: **10 passed, 1 skipped**. Skipped test requires an explicit
  `TEST_DATABASE_URL` for a clean PostgreSQL database. One upstream Starlette warning
  reports deprecation of the httpx-based test client; tests still pass.
- `.venv/bin/ruff check .`: passed.
- `.venv/bin/ruff format --check .`: passed (13 files).
- `.venv/bin/alembic upgrade head --sql`: passed; generated PostgreSQL DDL includes
  UUID identity, JSONB payload, timezone-aware timestamps, status check, source/event
  unique constraint and queue index.

Not executed: container build, Compose startup, live PostgreSQL migrations and the
PostgreSQL integration test. SQL generation does not prove live migration success.
Follow README instructions on a machine with Docker to complete that verification.
The Milestone 1 end-to-end demo has not been implemented or run.
