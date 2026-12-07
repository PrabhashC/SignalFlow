# Architecture — Milestones 0–3

```mermaid
flowchart TD
    UI[Local Streamlit control center] --> API
    Client[Synthetic form / fixture script] --> API[FastAPI: validate and authenticate]
    API --> Inbox[(PostgreSQL source_events + workflow_runs)]
    Inbox --> Worker[Separate durable worker: SKIP LOCKED]
    Worker --> Identity[Normalize and exact-match identity]
    Identity --> Rules[Deterministic qualification + demo routing]
    Rules --> Review[Persist rejected / needs_review]
    Rules --> Outbox[(Transactional action_outbox)]
    Outbox --> Adapter[CRMClient: mock implementation]
    Adapter --> Mock[(Mock records + idempotency receipts)]
    Mock --> Ack[Local action status + CRM mappings]
    Inbox --> Trace[Sanitized trace / SQL metrics]
    Outbox --> Trace
    Ack --> Trace
    Operator[Authenticated local operator APIs] --> Recovery[Retry / evidence-based reconciliation]
    Recovery --> Inbox
    Recovery --> Outbox
    Recovery --> Ack
    RulesRegistry[(Pinned rules registry)] --> Worker
    API --> RulesRegistry
    Worker --> Heartbeat[(Worker heartbeat)]
    Heartbeat --> Trace
```

One Python codebase, separate API and worker processes, one PostgreSQL database.
No queue broker, AI service, external CRM, outreach, deal creation or enrichment.

## Transactions and identities

Ingestion inserts a source event, its one-to-one workflow and acceptance audit entry
in one transaction. PostgreSQL uniqueness on `(source, external_event_id)` resolves
concurrent duplicate submissions. Different validated payload under an existing key
is a conflict. The event ID is also the workflow/correlation ID. HTTP requests have
separate generated correlation IDs in headers and structured application logs.

The event consumer locks one due pending event with `FOR UPDATE SKIP LOCKED`.
Normalization is deterministic. Ordered transaction-scoped advisory locks on domain
and email serialize identity creation even when no row exists yet; database uniqueness
is the final guard. A domain is submitted evidence, not independently verified ownership.
Names are never sufficient to merge. Contact/company conflicts become review cases.
Canonical records retain the originating event; every workflow also links its source
submission and matched canonical IDs. Validated source JSON remains separate from
canonical fields; it is not a byte-for-byte wire capture.

A savepoint contains identity changes, decision, rule snapshot/digest, routing, outbox
intents and audit. Failure rolls these back together; bounded event attempts and safe
error codes remain. Successful decisions clear previous errors. The inbox is then
`completed` (internal planning complete), while workflow status can remain
`awaiting_actions`. Review/rejection is terminal with no CRM action.

## External boundary and recovery

The action consumer first locks one eligible workflow, then one due action whose
predecessors succeeded. It invokes
`CRMClient`, then commits receipt/mapping, status, attempts and audit locally. Transient
adapter failures back off exponentially; permanent/exhausted failures flag the workflow
and cancel dependent actions. Unknown process/connection crashes roll back the local
transaction, leaving the action claimable.

Mock CRM uses a separate transaction, deliberately without foreign keys into the
uncommitted local action. Stable entity keys generate stable mock object IDs. A unique
action-key receipt makes repeated external effects safe. Crashing after the mock commit
but before local acknowledgement leaves one receipt and one object; replay reads that
receipt and finishes the local acknowledgement. This is tested explicitly. Mock tables
share the same database instance, so this does not test independent infrastructure failure.

Row locks remain held during a local adapter call. This is a small-demo trade-off;
remote adapters need bounded HTTP timeouts, lease/reconciliation policies and additional
failure tests. No distributed exactly-once guarantee is claimed.

## Inspection and safety

Trace/audit expose ordered codes, IDs, reasons, rule digest and demo owner, not source
payloads or exception strings. `/v1/*` endpoints require a local development API key.
Readiness checks database access, Alembic revision and core workflow tables; liveness
does not query PostgreSQL. Logs omit request bodies and query strings.

Operational metrics count synthetic records and statuses, acknowledged attempts, and
mean latency for completed workflows. Rolled-back attempts are not counted locally;
mock attempt state can be used in tests to inspect the external boundary. Review items
are persisted workflows, not an implemented operator dashboard. There is no real-data
retention/deletion policy or production access-control system yet.

## Milestone 2 controls

New ingestion pins validated rule content/version/digest and registers it before queueing.
The worker honors that snapshot across restarts. Version labels cannot silently acquire
new content; legacy snapshots remain intact. Source lineage exposes event-to-canonical
and first-seen links plus typed mock mappings, while keeping raw JSON separate.

Explicit operator mutations use a unique request key, body digest, durable result and
optimistic workflow generation. Replayed operator calls return their first result;
stale commands conflict. Lock order is inbox → workflow → actions for operator mutations,
and workflow → actions for dispatch. Operator workflow locks are `FOR NO KEY UPDATE`,
compatible with the request/audit foreign keys' key-share locks. Unrelated queued work
can proceed via `SKIP LOCKED`. Retry preserves completed actions and lifetime history,
resetting only failed/cancelled work and per-cycle budgets. No rules re-evaluation API
or arbitrary database editing is exposed.

Reconciliation checks mock receipt/object/kind/stable external identity before repairing
local acknowledgement/mapping state. Missing/conflicting remote evidence flags failure;
no CRM action is executed. Reconciliation is an explicit per-workflow control, not a
scheduled sweep. Shared mapping repairs affect all workflows linked to that entity.

Worker heartbeats and authenticated SQL diagnostics expose measured queues, state,
recent completion/retry rates, latency percentiles, replay prevention and rule/adapter
metadata. Heartbeat freshness is an observation, not proof that processing is healthy.
Operator controls are demo-only; read endpoints require the development API key.
The local Streamlit interface exposes these read APIs in Milestone 3.

## Milestone 3 local operator interface

`ui/app.py` is a Streamlit process. `gtm_engine.ui_client` reads the local API origin
and development key server-side, with bounded HTTP timeouts and no redirect/proxy
credential forwarding. It contains no SQL, ORM session, qualification/routing logic
or simulated CRM state. Streamlit session state retains only form fields, exact
attempted payload, API responses, selected IDs and display preferences.

A closed read-only projection layer (`records.py`) supplies authenticated catalog
and paginated record endpoints. Field/resource allowlists omit source/action JSON
and redact contact PII. Event scoping follows persisted canonical/workflow links,
including canonical records first seen in another event. Mock views expose actual
stored objects/receipts and their mappings. Qualification/assignment projections
are labeled; unimplemented signals/deals do not acquire placeholder records.

Intake presets submit normal events through the existing API. Exact body replay
preserves submitted_at and event identity; the backend remains authoritative. UI
submission is disabled outside demo or when readiness cannot be observed. Fault
injection also checks demo mode on the backend. No additional control endpoints or
schema migration were needed. Recovery/reconciliation mutations remain explicit
backend controls, outside this UI's modest M3 scope.

All views use manual refresh. No write occurs merely because Streamlit reruns a page;
POSTs occur only on explicit submit/replay actions. Counts before/after replay are
queried from the API; in-flight changes are reported honestly. Local Compose port
8501 is loopback-bound, and UI/API/worker remain separate processes. There is no
public hosting or production user-authentication claim.

## Milestone 4 LeadForge queue

```mermaid
flowchart LR
    A[Pinned LeadForge-derived data] --> B[Offline day-30 snapshot and evaluation]
    B --> C[Frozen model, scores and aggregate report]
    C --> D[Authenticated LeadForge API]
    D --> E[Streamlit ranked queue]
    E -->|Explicit operator submission| D
    D -->|Versioned policy and snapshot audit entry| F[Existing event inbox]
    F --> G[Existing worker, routing and outbox]
    G --> H[Mock CRM and workflow trace]
```

The API loads a digest-checked local artifact and checks model queue capacity
before accepting a submission. Source identity and the scenario determine the
idempotency key within each frozen run. The snapshot reference and score are
recorded in the same transaction as the accepted event. The worker still decides
qualification, owner and write eligibility using the existing versioned rules.
See [the LeadForge decision record](decisions/0005-leadforge.md).
