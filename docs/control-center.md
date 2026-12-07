# Local control center walkthrough

The UI is a window into the real local engine. All shown leads and CRM results are
synthetic; the mock connector does not contact HubSpot or any real person.

## Start and stop

From the repository root, with Docker/Compose running:

```sh
docker compose --profile ui up --build -d
```

Open http://localhost:8501. Compose starts DB, migrations, API, worker and Streamlit.
Stop with `docker compose --profile ui down`; data is preserved.

For native development, follow README to start PostgreSQL/migrations, FastAPI and
worker first, then run:

```sh
uv run --frozen streamlit run ui/app.py
```

Stop the native UI with Ctrl-C. Configuration is in `.env`: `API_BASE_URL` must be a
local HTTP origin and `DEV_API_KEY` must match the API's environment. Compose uses
`http://api:8000` internally. Keys stay server-side. The browser-facing ports bind to
loopback. No account, external credential or LLM connection is required.

## Walkthrough

1. **Overview:** inspect API/database readiness, recent worker heartbeat, mock CRM,
   unused AI connector and configured rules metadata. Empty workflow totals mean no
   records exist; an unavailable backend shows errors, never sample totals.
2. **Lead intake:** keep **Qualified inquiry**, enter only fictional details or keep
   the preset, and click **Submit synthetic lead**. The displayed HTTP 202 means
   durable acceptance. Copy the returned event ID. Click **Refresh backend state**
   until the actual processing state is completed. Observe rule reasons, demo owner,
   timestamped activity and the three mock actions. A stopped worker leaves pending
   state visible; the UI does not claim completion.
3. **Workflows:** select the returned ID or paste it into the UUID field. Inspect
   normalization/identity IDs, qualification reasons/version, assignment, dispatch,
   attempts, errors and receipts in chronological audit order. Open source lineage.
4. **Data explorer:** enable **Only records linked to the selected event**. Browse
   source events, organizations, contacts, qualifications, ownership assignments,
   workflow runs, audit entries, outbox and CRM mappings. Qualifications/assignments
   are stored on workflow_runs and labeled as projections. Source bodies are omitted;
   contact names/emails are redacted. Select signals/opportunities to see an honest
   not-implemented state. Page size/number control bounded read-only API requests.
5. **Mock CRM:** inspect actual mock objects, safe stored fields, external IDs and
   mapped canonical IDs. Switch collections to receipts or mappings. These objects
   are separate from internal organizations/contacts; no independent UI fixtures are
   used. The banner makes mock status explicit.
6. Return to **Lead intake** and click **Replay exact last submission** after the
   workflow has finished. The actual API response is HTTP 200 duplicate, with the
   same event ID. Before/after counts should be unchanged. Concurrent unrelated work
   can change totals; the UI shows that uncertainty instead of claiming a replay
   failure. Changing an existing key's payload produces a backend conflict.
7. Choose **Transient CRM failure**. This creates a new event key with an explicit
   one-time mock task fault. Submit, refresh, and inspect retry → success and attempt
   count 2. The default backoff is short, so the current retry state may pass before
   refresh; its chronological `action_retry` audit step remains visible afterward.
8. Choose **Missing evidence** and submit. Refresh to see needs review, missing-evidence
   reasons, no assigned owner and no CRM actions. No missing identity is invented.
9. Open **Operations**. Compare actual event/entity/mock totals, action states, replay
   prevention, recent retries, failures/review, throughput, latency samples and backlog.
   These come from authenticated SQL-backed endpoints, with observation time/window.
   Zero mock fees exclude compute, storage and labor; no commercial ROI is shown.

## Interaction and verification limits

Manual refresh is intentional; there is no background POST/polling loop. Repeated
identical form submissions retain the exact timestamp; the dedicated replay button
retains the complete attempted payload, including after an uncertain response.
No records are editable, and no unrestricted SQL console is exposed. Scenario forms
are disabled when readiness/demo mode is unavailable. The backend separately enforces
demo-only fault injection.

The 69-test suite includes Streamlit AppTest interactions connected to real FastAPI
handlers and temporary PostgreSQL, plus backend regressions. Native HTTP/API/worker
checks also exercised UI submission/completion/replay and explorer rendering. A browser
automation host was unavailable, so no screenshot or pixel/layout verification is
claimed; this walkthrough supplies the documented acceptance path instead. Docker
and its Compose profile were not executed in this environment.
