# GTM Systems Engine — Codex Project Instructions and Build Specification

> **Purpose:** Put this file at the **root of the VS Code repository** as `AGENTS.md`. Codex should read it before modifying the project. It provides the project context, architectural defaults, delivery plan, and engineering standards.
>
> **Status (December 7, 2026):** Milestones 0–3 are complete, including the local visual control center. Milestone 4 delivered the initial LeadForge benchmark and local demo. Milestone 5 delivered the scoring-timing and review-capacity experiment. Milestone 6 is complete per the project owner and covers paired replication across eight benchmark runs. Milestone 7 is next.
>
> **Primary goal:** Build a credible GTM Engineering portfolio system that could be adapted to solve real revenue-operations problems at a ~30-person B2B company. The objective is to demonstrate engineering depth, sound build-versus-buy decisions, operational reliability, and eventually measurable business ROI—not to found a startup or clone Clay.

## 1. Product thesis and constraints

**Central hiring test:** *Could a Head of Sales at a 30-person B2B company explain a GTM problem, and could we use this system to deliver a working, measurable solution?*

SignalFlow’s first application is a **LeadForge-based lead prioritization demo** for a sales team with limited review capacity. Evaluate whether a model surfaces more leads labeled as converting than a rules-based queue at the same capacity. Give operators consolidated account, contact, and engagement context and an auditable path from ranking through routing to a mock CRM action.

Non-negotiable design principles:

1. **Industry agnostic B2B**: support product and services sellers (industrial companies, consulting, logistics, manufacturing, professional services, B2B software), not only SaaS.
2. **Systems engineering over AI theater**: reliable ingestion, normalization, identity resolution, databases, events, CRM connectors, workflow execution, tests, and monitoring matter more than having many AI agents.
3. **Buy/integrate before cloning**: use existing products when appropriate. Build adapters and company-specific logic; don't recreate HubSpot, Clay, Cargo, enrichment databases, or a comprehensive CRM UI.
4. **Operational correctness first**: idempotency, retries, permissions, traceability, and safe defaults are core—not polish added at the end.
5. **Evidence over marketing**: distinguish real public signals, synthetic/test leads, simulated CRM records, engineering benchmarks, and genuine business results. Never portray simulated opportunities, pipeline, customers, conversions, or revenue as real.
6. **Prototype first, partners later**: initially use synthetic/demo data, test accounts, and appropriately licensed public sources; a real company pilot may follow after a working demo.
7. **Learning-oriented**: explain important implementation choices so the human owner understands and can modify every important subsystem.
8. **Avoid overengineering**: one functioning vertical slice with tests is better than 15 incomplete integrations or a microservices architecture.

## 2. What Codex should do on first invocation

1. Inspect repository contents, existing instructions, dependencies, and tests. **Preserve existing work**; don't overwrite without reason.
2. If this is a blank repo, scaffold the foundation described below.
3. Implement **Milestones 0 and 1 only** in the first pass. They produce a runnable end-to-end demo using mock integrations. Do not try to build all roadmap milestones in one shot.
4. Run automated tests and, if local tooling supports it, run the demo path. Report results honestly; if Docker/dependencies aren't available, specify what was not run and why.
5. Update `README.md`, add `docs/architecture.md`, and record any material change to the defaults here in `docs/decisions/`.
6. In the final implementation summary, state what changed, what commands to run, test outcomes, technical trade-offs, unresolved risks, and the next smallest milestone.

**First-pass definition of success:** A synthetic lead event can be submitted to an API, stored safely, normalized and deduplicated, qualified against explicit rules, assigned a simulated sales owner, written or scheduled for upsert into a **mock CRM**, and traced from ingestion to final action. Replaying the same event must not create duplicate business objects or external actions. All this must be testable without API keys or outbound network access.

## 3. Architecture: modular monolith, not microservices

```text
[Inbound webhook / API / fixture loader / future public connector]
                           |
                           v
                   FastAPI ingestion
            validate + source/event identity
                           |
                           v
            PostgreSQL event inbox / raw source
                           |
                           v
                 Durable worker process
           normalize -> resolve identities
                           |
                           v
        qualification rules -> explain decision
                           |
                           v
        owner routing -> proposed sales action
                           |
                           v
          transactional action outbox
                           |
                           v
          CRM adapter (MOCK initially)
             |           |           |
          records     audit log    action status
                           |
                           v
              trace + metrics endpoints

[Optional AI service] can assist with bounded extraction/classification,
 but deterministic business rules remain authoritative for routing/writes.
```

Design principles:

- **Single Python codebase**, distinct API and worker processes, one PostgreSQL database.
- Transactional persistence separates internal decisions from external side effects. The database is the source of truth for in-flight workflow state; the external CRM is a separately synchronized system.
- Prefer **at-least-once processing plus idempotent effects** rather than claiming impossible general exactly-once delivery across services.
- Store source identifiers and provenance for every normalized signal/record. Preserve the ability to replay, diagnose, and reconcile.
- Separate domain logic from adapters so HubSpot, another CRM, or a mock implementation can be swapped.
- Do not add Kafka, Kubernetes, a vector database, or a distributed agent framework until a demonstrated need exists.

## 4. Default technology choices (adjust only with a documented reason)

| Layer | Default | Why |
|---|---|---|
| Runtime | Python 3.12+ | Readability, API/data/AI ecosystem |
| HTTP API | FastAPI + Pydantic v2 | Typed ingestion contracts and validation |
| Database | PostgreSQL | Durable transactional state, constraints, SQL analytics |
| ORM/migrations | SQLAlchemy 2 + Alembic | Explicit persistence models and schema evolution |
| Job execution | PostgreSQL-backed work queue with safe row claiming (`FOR UPDATE SKIP LOCKED`) | Real durability without another infra dependency in v1 |
| Developer environment | Docker Compose + `uv` or `pip` | Reproducible API/worker/db locally; pick one package manager and document it |
| Tests | pytest + HTTP API integration tests | Verifiable behavior, including failure recovery |
| CRM | `CRMClient` interface + local mock; HubSpot developer/test environment later | Testable without external credentials |
| AI | Optional `IntelligenceProvider` interface, mock first | AI must not be necessary for a reliable base workflow |
| Logging | Structured JSON logs + correlation IDs | Traceable operations and troubleshooting |
| Metrics | SQL-backed operational metrics + basic endpoint | No heavy observability stack required initially |
| UI | CLI/API docs initially; local Streamlit control center in Milestone 3 (or reuse an existing lightweight UI if already present) | Make the real backend observable and demonstrable without cloning a CRM |

Keep dependency versions compatible and lock them in the repository. Avoid unsupported claims about specific latest versions or service pricing.

## 5. Suggested repository structure

```text
.
├── AGENTS.md
├── README.md
├── .env.example
├── .gitignore
├── compose.yml
├── pyproject.toml
├── alembic.ini
├── migrations/
├── src/gtm_engine/
│   ├── main.py                  # FastAPI app
│   ├── config.py                # environment/settings
│   ├── db.py                    # sessions/transactions
│   ├── models/                  # SQLAlchemy models
│   ├── schemas/                 # Pydantic request/response types
│   ├── api/                     # health, ingest, trace, metrics
│   ├── domain/
│   │   ├── normalize.py
│   │   ├── identity.py
│   │   ├── qualification.py
│   │   ├── routing.py
│   │   └── action_planning.py
│   ├── workers/                 # inbox/outbox consumers
│   ├── connectors/
│   │   ├── crm_base.py
│   │   └── crm_mock.py
│   ├── intelligence/            # bounded, optional AI interface
│   └── observability/
├── config/
│   └── demo_rules.yaml
├── fixtures/
│   └── demo_lead_events.json
├── scripts/
│   └── run_demo.py
├── tests/
│   ├── unit/
│   └── integration/
├── ui/                              # Milestone 3: local visual control center
└── docs/
    ├── architecture.md
    ├── demo.md
    ├── decisions/
    └── measurement-plan.md
```

This layout is guidance, not an excuse to create empty modules. Keep the smallest useful structure while implementing.

## 6. Domain model: maintain clear distinctions

These are **conceptual entities**, not a demand to create every table immediately. Build the first-pass tables required by the thin vertical slice and migrate incrementally.

| Entity | Purpose / essential fields |
|---|---|
| `source_events` | Original inbound event; `source`, `external_event_id`, `event_type`, `received_at`, raw JSON, processing state; unique `(source, external_event_id)` |
| `organizations` | Canonical company; normalized name, verified domain if available, provenance, timestamps; use cautious matching |
| `contacts` | Canonical person; normalized email when available, linked organization, provenance; no invented identities |
| `signals` | Commercial fact/event linked to source and company; type, evidence, received/detected time, source quality |
| `qualifications` | Decision (`qualified`, `rejected`, `needs_review`), rule/config version, reasons, evidence, evaluated time |
| `ownership_assignments` | Routing decision, assigned owner, rule version, timestamp, reason |
| `action_outbox` | Intent to perform an external action; unique logical action key, status, attempts, next attempt, error |
| `crm_mappings` | Internal entity ID + external provider/entity ID; enables idempotent upserts and reconciliation |
| `workflow_runs` | Workflow status, timestamps, event correlation, error summary and step trace |
| `audit_entries` | Who/what changed a record or decision; time, action, before/after where safe |
| `opportunities` (later) | Actual sales pursuit/deal object with stage and owner; **do not** equate every incoming signal with a qualified CRM opportunity |
| `rulesets` (later) | Versioned account qualification and territory/ownership rules |

Minimum schema discipline:

- Prefer UUID primary keys, UTC timestamps, explicit enums/status values, useful indexes and unique constraints.
- `source_events` uniqueness guarantees duplicate submissions don't become duplicate processing work. Concurrent requests must be tested.
- Normalization is deterministic; fuzzy matching should create a review candidate, **not automatically merge organizations**.
- If domain/email is absent, don't invent it. Names alone often aren't sufficient for safe automatic merges.
- Keep the original source payload separate from canonical fields; track provenance and processing decisions.
- Don't create a real CRM deal or claim sales qualification merely because an unverified lead was submitted.

## 7. First end-to-end use case: synthetic inbound inquiry

The first workflow is a **technical proof path**, not the chosen final business problem. It exists to exercise infrastructure across ingestion → decision → action → trace.

**Input:** POST `/v1/events/lead-received` with an `Idempotency-Key` header (or a documented source/event key) and validated JSON. Suggested fields:

```json
{
  "source": "demo_web_form",
  "external_event_id": "lead-demo-001",
  "company": {"name": "Northstar Fabrication", "domain": "northstar.example"},
  "contact": {"name": "Morgan Lee", "email": "morgan@northstar.example"},
  "interest": "industrial automation consulting",
  "country": "US",
  "submitted_at": "2026-11-15T12:00:00Z"
}
```

All names, events, and domains in this example are fictional demo fixtures. The `.example` domain is intentionally non-routable.

**Expected flow:**

1. API validates schema, records source metadata and persists the raw event. For a known event key, respond consistently without duplicating side effects.
2. Worker claims pending events safely, normalizes text/domain/email, and matches or creates canonical company/contact records.
3. A versioned **deterministic** ruleset classifies the lead as `qualified`, `rejected`, or `needs_review`, with explicit reasons (for example country supported and service capability match). Missing evidence means uncertainty, not invented facts.
4. For qualified leads, a deterministic routing policy assigns one configured **demo** owner. For others, record the decision and queue review if appropriate.
5. Create appropriate action intents, such as `upsert_company`, `upsert_contact`, and `create_followup_task`; use a mock CRM by default. Never send real email or make unauthorized external writes.
6. Persist attempts, receipts and action status; track a complete event/record trace.
7. Expose `GET /v1/events/{event_id}/trace`, a basic operational metrics endpoint, and health/readiness endpoints. Protect diagnostics from sensitive payload leakage.

**Error and replay contract:**

- Retry transient action failures with bounded exponential backoff; distinguish permanent validation/configuration failures.
- Dead-letter or flag terminal failures for manual reprocessing, with visible diagnostic context.
- Enforce idempotency in the database **and** at the external action boundary. Unique event ingestion alone is not enough.
- On crash between an external CRM action and local acknowledgement, the operation must be safely repeatable or reconcilable via an external ID/upsert strategy.
- Simulate a transient mock CRM error and show successful eventual completion without duplicate actions.
- Build deterministic replay and unit tests; no dependence on external LLM calls or company data.

## 8. API contract — initial endpoints

- `GET /health` — liveness.
- `GET /ready` — required dependencies accessible.
- `POST /v1/events/lead-received` — accept and durably acknowledge a synthetic inbound event. Return event/workflow ID and accepted/duplicate status; don't claim external work has completed synchronously.
- `GET /v1/events/{id}/trace` — ordered workflow steps, decisions and action outcomes (sanitized).
- `GET /v1/metrics` — basic counters and latency/reliability summary. Label demo metrics as such.

Document JSON requests/responses, validation errors, and how async processing completion is observed. Local mode may use a development API key; never expose unprotected write endpoints in a publicly reachable environment.

## 9. Configuration and operational safety

- Demo config defaults: `APP_ENV=demo`, `CRM_PROVIDER=mock`, `AI_PROVIDER=mock`, `ALLOW_EXTERNAL_WRITES=false`.
- Store credentials only in environment variables or a secret manager; commit `.env.example`, never `.env` or API keys.
- Version configuration or store a digest with every decision so outcomes can be reproduced.
- Add timeouts and bounded retry policy for outbound HTTP; do not log full PII-bearing event bodies.
- Provide an action approval gate before actual outbound messaging or irreversible actions. **No email or sales outreach in v1.**
- Keep the first iteration single-organization, local-only. Do not advertise it as production multi-tenant software.
- Test and document data retention/deletion considerations before handling real customer data.
- Respect API rate limits, permissions, and data access terms. Do not scrape restricted sites.

## 10. Testing and definition of done for Milestones 0–1

Required automated tests:

- Input validation, including malformed payload and missing identifiers.
- Duplicate event submission, including simulated concurrent duplicate requests.
- Domain/email normalization and exact-match deduplication; ambiguous organizations sent to review.
- Rule evaluation: qualified, rejected, and needs-review paths; stable explanation and rule version.
- Deterministic owner assignment, including no-eligible-owner behavior.
- Transactional action creation and no duplicate mock CRM object/action on replay.
- Transient CRM error → retry/backoff → success; permanent error → surfaced terminal state.
- Trace/audit entries exist and don't disclose secrets.
- Database migrations work against a clean PostgreSQL instance.

Acceptance demo:

1. Start API, worker and database locally from documented commands.
2. Submit a fixture event and observe `accepted`.
3. Poll the trace and observe normalization, decision, assignment and successful mock CRM action.
4. Submit the exact same event again; demonstrate unchanged logical entity/action counts.
5. Inject a one-time mock CRM failure; demonstrate retry and final success.
6. Submit an incomplete lead and show `needs_review`, not fabricated enrichment or an invented opportunity.
7. Run the test suite and show results.

Required README: prerequisites, local setup, environment configuration, migrations, launch/stop, example curl/API examples, tests, demo sequence and known limitations.

## 11. Delivery roadmap (finish one milestone before starting the next)

**December 7, 2026 sequencing update:** The project owner reports Milestones 0–6 complete. Start with Milestone 7 and proceed in order through Milestone 12. Verify local API, database, and worker readiness before demonstrating the intake-to-mock-CRM path. Section 2 and the prompts in §§14–15 apply to the earlier build stages.

### Milestone 0 — Repository and infrastructure

- Scaffold Python application, code quality tools, Compose, Postgres connection, migrations, local config and health/ready endpoints.
- Add first schema and minimal tests; README supports clean-room setup.

### Milestone 1 — Working vertical slice (**first Codex execution target**)

- Implement one event ingestion path, normalization/deduplication, simple rules, routing, Postgres-backed worker, durable action outbox, mock CRM, status/trace/metrics and failure/replay tests.
- Acceptance: all seven demo checks in §10 pass (or blockers documented explicitly).

### Milestone 2 — Strengthen the shared foundation

- Add stronger concurrent processing, reconciliation, more complete CRM mappings, source lineage, configurable rule/version management, diagnostic instrumentation, reprocessing controls and a concise operational dashboard or diagnostics endpoint. Milestone 3 expands this into the interactive operator UI.
- Measure latency, throughput, duplicate prevention, error recovery and cost per processed record.

### Milestone 3 — Local visual control center (operator UI and transparent demo)

**Purpose:** Make the real system inspectable and demonstrable to its owner and to a nontechnical Head of Sales. This is a local operator interface layered over the existing FastAPI/worker/Postgres/mock-CRM architecture, **not** a new CRM or an ornamental frontend. Begin only after Milestone 2 meets its tests and operational baseline.

- **Local access:** Run a small browser UI on the developer's laptop (Streamlit is the default; reuse an existing suitable UI instead of creating a second stack). Provide one documented command or Docker Compose profile to start it. No public hosting, paid services, external accounts, or real customer data are required.
- **Lead intake:** Display a clearly labeled synthetic lead form with company, contact, interest and source/event identity. Submit through the same authenticated FastAPI ingestion endpoint used by other clients. Show the actual accepted/duplicate response and event ID; do not mark asynchronous steps complete prematurely.
- **Workflow explorer:** List actual workflow runs and show an event-level, chronological view of ingestion, identity resolution, qualification with reasons/ruleset version, owner assignment, action-outbox dispatch, mock CRM result, retry/error states, and timestamps. Provide a manual refresh or safe polling mechanism; show pending and failed states honestly.
- **Data explorer:** Provide read-only, paginated inspection of relevant Postgres business records (source events, canonical organizations/contacts, qualifications, assignments, workflow runs, audit entries, outbox, and CRM mappings). Identify which tables or models are not implemented. No unrestricted SQL console or direct database editing from the UI.
- **Mock CRM explorer:** Show the records that the existing mock CRM actually contains and their links/mappings to canonical records. Label mock vs real connector status conspicuously. Do not display invented CRM objects from a separate UI fixture, and do not implement a comprehensive CRM clone.
- **Operations view:** Display measured counts, states, recent latency/throughput, duplicate prevention, retries, failures, and backlog using actual backend telemetry. Show evidence for each total and make demo/test status conspicuous; never present synthetic commercial ROI as real.
- **Scenario controls:** Supply a few deterministic local demo actions or fixture presets: successful qualification and routing; duplicate submission (unchanged logical object/action count); ambiguous/incomplete lead (`needs_review`); and a one-time mock CRM transient failure (visible retry then success). If safe scenario controls do not yet exist, add narrowly scoped demo-only endpoints instead of bypassing service logic. They must be disabled outside local/demo mode.
- **Module visibility:** Show high-level component status (API, worker, database, CRM adapter, ruleset, optional AI connector) and which adapter is active. Show workflow stages and configuration metadata, not secrets or internal implementation details that are unnecessary for the user.
- **Boundaries:** UI reads and writes through authorized backend APIs, not by reproducing qualification, routing, deduplication, or worker state in frontend code. Keep server-side validation and idempotency authoritative. Sanitize traces, redact secrets/PII as appropriate, and restrict local demo actions to development environments.
- **Documentation/tests:** Update README and `docs/demo.md` with exact start/stop commands, screenshots or a short walkthrough, known limitations, and tests for UI-to-API interactions. Prefer a coherent, modest interface with meaningful empty/loading/error states over visual polish.

**Milestone 3 acceptance demo:**

1. From a clean local setup, open the web UI and see live health/connection indicators.
2. Submit a synthetic lead in the UI; follow the same backend event ID to completed processing, rule explanation, owner assignment, outbox action and mock CRM record.
3. Inspect the corresponding source event, canonical organization/contact, qualification, assignment and CRM mapping; show the distinction between internal records and mock CRM objects.
4. Resubmit the same source/event ID; show the duplicate response and unchanged canonical objects and external action counts.
5. Run a one-time mock CRM failure scenario; observe retry/attempt count and final success without duplicate actions.
6. Submit an incomplete/ambiguous lead; see `needs_review` with a grounded explanation rather than fictitious enrichment.
7. Confirm that the operations view reflects these actual events, and run/document relevant tests. All features must work without LLM keys or outbound network access.

**Scope exclusions:** No signal discovery/generation module yet, no new public-data scraper, no outbound messaging, no live CRM connection, no AI agent dashboard, and no redesign of the underlying system just to accommodate the UI. Those decisions belong to later milestones after a real business problem is understood.

### Milestone 4 — LeadForge prioritization demo

- Pin one versioned LeadForge v1-derived bundle and difficulty tier. Extend the acquisition calendar so training labels mature before validation scoring and validation labels used for model selection mature before test scoring. Preserve the day-30 scoring cutoff and 90-day label window. Record the generator changes, configuration, and seed so the bundle can be reproduced. Reuse the existing control center to display a ranked queue with account and contact details, engagement available at scoring time, missing fields, and evidence behind the score.
- Compare a simple model with a documented fit-and-engagement rules baseline. Freeze both ranking methods, eligibility, review capacity, and tie-breaking before evaluating the holdout. Report precision at K, positive labels captured, the difference between queues, sample sizes, and uncertainty on the same held-out cohorts. Use the top 20% per cohort as the initial demo capacity.
- Score at day 30 using an explicit feature allowlist and apply the same cutoff to the displayed context. Use `converted_within_90_days` only as the evaluation label, exclude `total_touches_all` and other future information, and use raw IDs for joins and checks only. Split chronologically, fit preprocessing on training data, tune on validation, and ensure training labels mature before held-out scoring starts. Check account overlap. Exclude leads already closed by day 30 if reliable point-in-time status is available. Otherwise describe the task as ranking the published 90-day label.
- Keep routing and mock CRM writes under explicit policy. Trace the source snapshot, score and model version, policy and owner assignment, outbox attempts, and final mock CRM result.

**Milestone 4 acceptance demo:**

1. Reproduce the offline comparison from the pinned dataset and verify that the cutoff and feature checks pass. Report whether the model wins, ties, or loses.
2. Open a ranked lead in the control center, inspect its source-backed context, and follow its assignment and mock CRM result through the existing workflow trace.
3. Show that replay adds no logical CRM writes, a transient failure retries to one successful write, and an ambiguous lead enters `needs_review` without a CRM write.
4. Label the results as simulated ranking and workflow evidence. Real conversion lift or faster conversion requires a prospective pilot.

### Milestone 5 — LeadForge scoring timing and review capacity

1. **Measure conversions that are still actionable at scoring time.** Verify that the versioned LeadForge-derived bundle provides reliable event timestamps and point-in-time closure status. At each scoring cutoff, include only leads still open and label conversions occurring after the cutoff through day 90 from lead creation. If the available bundle cannot establish closure status or conversion timing, extend the generator to expose the required events and verify their consistency before evaluating this outcome. Keep future events and labels out of the scoring inputs.
2. **Compare day 14 with day 30.** Use day 30 as the reference. Rebuild features as of each cutoff and fit the frozen model for that cutoff using earlier cohorts. Compare it with the documented fit-and-engagement rules using the same eligible leads, review capacity, and tie-breaking at each cutoff. Use validation to select the primary scoring day before opening a fresh chronological holdout, and preserve label-maturity checks. Report each cutoff’s eligible lead count, conversion rate, precision at capacity, positive labels captured, and time from scoring to conversion among selected positives.
3. **Increase held-out evidence and test capacity sensitivity.** Extend the acquisition calendar to add held-out months and independent simulated accounts. Keep the top 20% per monthly cohort as the primary review capacity and report 10% and 30% as sensitivity checks. Freeze those capacities before evaluating the holdout. Report paired model-versus-rules differences with account-clustered uncertainty, alongside lead, account, and cohort counts.

**Milestone 5 acceptance:** Reproduce the experiment from a pinned generator configuration and seed. Verify eligibility, feature cutoffs, label timing, and chronological separation. Report the day-14 and day-30 results at all three capacities, including ties or losses, and explain how the eligible pool changes by day. Treat time to conversion as observed lead time in the simulation. Estimating the effect of earlier sales action requires a prospective pilot.

### Milestone 6 — Paired LeadForge replication and reporting

- Use the existing Milestone 5 development and holdout populations (seeds 43 and 44) as run 1. Pair its frozen report with a new Milestone 4 day-30 evaluation trained and validated on the same development cohorts and scored on the same underlying holdout. Rebuild the Milestone 4 eligibility and 90-day label from those histories. Keep the original seed-42 result as a historical reference outside the eight rows.
- After verifying run 1, preselect seven distinct development and holdout seed pairs. Generate each pair once using the pinned intermediate-tier generator, population sizes, and acquisition calendars from Milestone 5. Derive both milestone evaluations from those same histories. Keep the feature cutoff, label-maturity checks, account separation, rule weights, tie-breaking, and model selection fixed under the documented protocols. Fit on training data and tune only on validation. Preserve per-run settings, dataset fingerprints, and reports.
- Within each run, compare the two day-30 protocols at 20% capacity and report how eligibility and labels change together. Compare day 14 with day 30 under the Milestone 5 definition at both 20% of each eligible pool and a fixed number of slots per acquisition month. For the fixed-slot comparison, use the smaller of the two monthly review counts under the 20% policy for both cutoffs and both ranking methods. Apply it to the same frozen rankings. Retain the 10% and 30% checks as supporting detail.
- Produce a main table with eight paired run rows. Include seeds, eligible leads at each cutoff, and the number of day-14-eligible leads that closed by day 30, split into won and lost. Reconcile those counts to the day-30 eligible pool. Show review slots, positives captured, precision, the model-minus-rules difference, and paired uncertainty. Show both Milestone 5 cutoffs at 20% and at equal slots, and report the validation-selected day. Keep time to conversion and capacity sensitivity in supporting detail. Summarize median, range, and wins, ties, and losses across runs for each comparison.

**Milestone 6 acceptance:** Verify matching underlying populations within each row, equal monthly slots in the fixed-slot comparison, and reconciliation of the cutoff eligibility counts. Preserve all eight preselected results, including ties and losses, and generate the table from saved reports. Resolve or disclose failed or missing runs. Describe scoring-timing differences as simulated policy comparisons. A prospective pilot is needed to estimate the effect of earlier sales action.

### Starting the next milestone

- Implement one requested milestone at a time. In the implementation checkout, inventory existing code, tests, migrations, and saved benchmark reports before planning changes. Reuse any capability that already meets the criteria. Verify the local API, PostgreSQL, and worker before demonstrating the live workflow. Document missing artifacts or blocked verification.
- Keep the existing predictive model, preprocessing, feature allowlists, ranking rules, tie-breaks, seeds, splits, label-maturity checks, evaluation cohorts, and saved results frozen under their respective Milestones 4–6 protocols. Reference the versioned artifacts and preserve the original reports. Treat exploratory capacity settings and operator decisions as separate from benchmark policy.
- Use a shared, server-side point-in-time evidence contract for profiles, rankings, replay, and recommendations. Include only information available by the declared scoring time. Keep future outcomes and evaluation labels confined to evaluation paths. Operator actions recorded after a historical cutoff cannot become historical features or evidence.
- Each milestone must leave the documented local app runnable with the mock CRM and without provider keys. Add the listed regression tests and document the exact local start, migration or import, demo, and verification commands as applicable.

### Milestone 7 — Lead Intelligence 360

- Extend the existing control center with a unified profile for each imported LeadForge lead. Link account, contacts, marketing and website engagement, recorded sales activity, available scores, and missing fields. Resolve links using existing source identifiers and surface ambiguous matches for review.
- Expose a read-only profile by dataset version, lead, and scoring cutoff. Include evidence references, source and availability timestamps, snapshot identity, and score and model version where available. Surface ineligibility or absent scores explicitly. Reuse frozen scores or their frozen scoring path and show the documented basis for ranking wherever available.
- **Acceptance and tests:** Verify stable joins and provenance, missing and ambiguous records, exact cutoff boundaries, and unchanged frozen scores. Insert a post-cutoff event and outcome label and verify that they cannot appear in the decision-time API or UI.
- **Demo:** Open an imported lead from the existing queue. Inspect its account, contact, engagement, recorded activities, score metadata, at least one underlying evidence record, and an unavailable field.

### Milestone 8 — Capacity-constrained Sales Decision Workbench

- Extend the queue with cohort and cutoff selection, display filters, review-capacity controls, and side-by-side model and rules rankings. Use the same eligibility, slots, and tie-breaks across methods within each comparison. Default to the documented 20% per-month policy and retain the 10% and 30% settings. Show slots, selected counts, ranks, and queue overlap. Apply display filters without silently changing eligibility or slot counts.
- Replay day 14 and day 30 using their frozen snapshots and rankings. Offer both 20% of each eligible pool and the smaller of the two monthly slot counts applied to both cutoffs and both methods. Show evidence added between snapshots, rank and selection changes, and eligibility transitions. Keep outcome-bearing won/lost reconciliation in the evaluation view. Keep replay read-only and show any actual demo execution state separately from historical state.
- Persist authorized selection, deferral, and overrides with actor, timestamp, reason, snapshot, ranking policy, and replaced decision where applicable. Enforce the slot limit server-side, including concurrent overrides. A selection does not authorize a CRM action.
- **Acceptance and tests:** Check capacity rounding against the frozen protocol, monthly slot parity, stable ties, empty cohorts, closure and eligibility transitions, concurrent selections, and persistence after refresh. Verify replay creates no actions and historical snapshots exclude later evidence and operator decisions.
- **Demo:** Compare both rankings at 20% in one cohort. Toggle equal monthly slots, open a lead whose evidence or eligibility changed, and record an override within capacity. Reload and inspect the decision history.

### Milestone 9 — Evidence-grounded Next Best Action

- Produce a typed proposal for a selected lead using the declared snapshot, operator decision, and an allowed action such as qualification review, preparing a follow-up task, nurture review, or requesting missing information. Include rationale, evidence references, missing information, and uncertainty. Validate referenced evidence against the same snapshot. Abstain or request review when the evidence is insufficient.
- Start with deterministic recommendations. Any optional provider must use the same schema, evidence validation, and safe fallback for timeout, malformed output, or unsupported claims. Keep recommendation logic independent of frozen ranking and routing policy. Treat source text as data.
- Let an authorized operator approve, edit, defer, or reject. Persist the original proposal, its version and evidence, the operator's decision and reason, and the exact approved action payload. An edit requires approval of the revised payload. Use the decision history to avoid resurfacing an unchanged dismissed proposal without new evidence or explicit review.
- **Acceptance and tests:** Cover fabricated references, future data, insufficient evidence, unavailable providers, invalid actions, unauthorized decisions, and stale approvals. Verify recommendations and approval requests cannot directly write to a CRM or send communications.
- **Demo:** Open a selected lead, inspect the cited evidence, edit the suggested task, and approve the revised payload. Reject a second proposal and verify its decision history.

### Milestone 10 — Durable CRM handoffs

- Connect an approved action to existing owner routing, workflow trace, durable outbox, and mock CRM adapter. Persist the handoff intent atomically with approval consumption. Use a stable idempotency key per approved action, and revalidate authorization, approved payload version, and current dispatch eligibility before enqueueing. Route unresolved assignments to review.
- Create an assigned mock CRM task with a due date, action summary, evidence references, and open questions. Distinguish delivery state from task lifecycle. Track completion and overdue escalation in the local workflow. Carry provenance from snapshot and ranking through approval, owner, attempts, and CRM receipt. Use bounded retries, visible terminal failures, and safe reprocessing or reconciliation after ambiguous acknowledgements. Keep outbound messaging disabled.
- **Acceptance and tests:** Verify absent or superseded approval blocks enqueue, duplicate submissions and concurrent dispatch produce one logical task, transient failures recover, and a crash after the mock write can reconcile without duplication. Cover invalid owner, terminal failure, overdue escalation without duplicate alerts, and task completion.
- **Demo:** Dispatch an approved task, inject a one-time mock CRM failure, and inspect the retry and receipt. Replay the approval, confirm one task, then mark it complete and inspect the full trace.

### Milestone 11 — Closed-loop feedback and evaluation

- Record append-only operator selections, overrides and reasons, recommendation dispositions, routing and delivery events, task outcomes, and feedback. Link them to the lead, snapshot, recommendation version, and action. Keep operator and mock task outcomes distinct from simulated conversion labels. Feedback informs review and future experiment design. Updating the predictive model or benchmark requires a separate authorized experiment.
- Publish a repeatable local demo with pinned fixtures and documented reset steps. Report operational metrics such as approval and override rates, time to handoff, task completion, retries, and duplicate prevention with denominators, observed windows, and missing outcomes. Compare workflows against a documented baseline only where both use comparable scenarios and measurements.
- Surface saved benchmark evidence alongside workflow metrics with explicit dataset and protocol labels, capacity, sample size, uncertainty, and mixed results. Report simulated ranking and lead-time evidence as such. Estimating real conversion lift, faster conversion, or attributable ROI requires a prospective pilot with an appropriate comparison and outcome measurement.
- **Acceptance and tests:** Reconcile metrics to source events, cover duplicate and out-of-order feedback and incomplete tasks, and verify reproducibility. Confirm feedback, task results, and evaluation labels cannot enter the frozen ranking or historical recommendation paths.
- **Demo:** Run the pinned intake or import through profile, queue, recommendation, approval, mock CRM, and recorded outcome. Show a rejected or overridden decision and a recovered failure. Inspect the underlying events for the reported counts and open the saved benchmark report.

### Milestone 12 — Optional integrations and portfolio case study

- Consider a HubSpot developer/test adapter only for a demonstrated gap and with project-owner approval before connecting any account or using real data. Gate it behind explicit configuration, narrow permissions, idempotent operations, and reconciliation. Keep the mock path as the default and test the adapter with a fake in CI.
- Consider bounded LLM extraction or classification only for a demonstrated need. Require typed outputs, provenance, uncertainty, evaluation fixtures, human review, and a local fallback. AI cannot change routing policy or contact people.
- Document a reproducible setup, short demo, architecture and build-versus-buy decisions, tests, benchmark methodology and results, measured operating costs or clearly labeled estimates, and limitations. If a real pilot is authorized, capture a before/after process baseline, adoption, reliability, actual commercial outcomes where available, and attribution limits. Obtain approval before publishing or connecting real systems.
- **Acceptance and tests:** Reproduce the case study's claims from saved benchmark reports and measured workflow records. Verify a clean local setup and the default mock path. For any enabled adapter, verify configuration gates, permissions, rate-limit handling, retry and reconciliation behavior, and sanitized diagnostics. Record which optional integrations were exercised.
- **Demo:** Follow the setup guide in a clean checkout, reproduce the core mock workflow and open its supporting benchmark and operating evidence. Demonstrate any authorized test integration separately.

## 12. ROI and evaluation framework

**Engineering proof available immediately** (measured on labeled fixtures or test systems): processing latency, successful workflow completion, action error/recovery rate, duplicate rate, routing correctness, benchmark decision precision/recall, data freshness, estimated provider cost, operator interventions.

**Financial ROI available only after a valid baseline/pilot**: hours saved, lead response-time reduction, follow-up compliance, qualified sales opportunities created, proposal turnaround, conversion impact, contribution margin and true costs.

For a real pilot, use a defensible model:

```text
Monthly labor value = (baseline minutes - new minutes) × monthly volume
                      ÷ 60 × fully loaded hourly labor cost
Monthly verified benefit = labor value + attributable incremental gross profit
Monthly net benefit = verified benefit - incremental monthly operating cost
Simple first-year net return = 12 × monthly net benefit - one-time build/deployment cost
```

State assumptions, sample size, uncertainty, and attribution limits. If incremental gross profit cannot be credibly attributed, report operational impact alone. Never invent customer wins or actual revenue.

## 13. Coding standards and work process

- Typed, readable Python; small focused functions; explicit exceptions and state transitions.
- Separate business logic from FastAPI route handlers, SQLAlchemy ORM, and vendor adapters.
- Favor DB constraints and transactional correctness over in-memory `seen` sets.
- Keep fixtures and fake adapter deterministic for tests.
- Add relevant tests with every feature and run them; avoid passing code that was never exercised.
- Document infrastructure/technology trade-offs in short ADRs (`docs/decisions/`).
- Keep a `docs/architecture.md` diagram updated when event flow or ownership changes.
- Avoid broad refactors unrelated to the current milestone.
- Do not silently install paid services, incur cloud expenses, create external accounts, send email, or access private data.
- If a decision requires credentials, external permissions, or payment, implement a mock/local path first and clearly flag the decision for the project owner.

### Expected communication from Codex after each iteration

1. **Implemented:** the specific modules and behavior delivered.
2. **Why:** architectural reasoning and build-versus-buy decisions.
3. **Verification:** tests run, results, and any unverified assumptions.
4. **Run it:** exact local commands and how to observe the demo.
5. **Next:** a narrowly scoped next milestone and any human decisions genuinely required.

## 14. Starting prompt for Codex

Paste this in the VS Code Codex chat after placing `AGENTS.md` at the repository root:

> Read the root `AGENTS.md` carefully. Inspect this repository and implement **Milestones 0 and 1 only**. Start with a runnable FastAPI + PostgreSQL API/worker foundation and complete the synthetic inbound-event-to-mock-CRM vertical slice. Prioritize data correctness, durable processing, idempotency, tests and clear local setup. Make reasonable choices when details are unspecified, document deviations, run everything you can, and summarize files changed, tests, demo commands, and unresolved blockers. Do not implement real outreach, paid integrations, or the later business applications yet.

---

**Final success criterion:** The repository should prove the ability to engineer, integrate, operate, evaluate, and explain a GTM system that can later be configured for a real, measurable commercial problem—not merely a lead-generation script or impressive-looking collection of agents.


## 15. Milestone 3 execution prompt for Codex (use only after Milestone 2 is verified)

> Read the root `AGENTS.md` and inspect the existing repository. Implement **Milestone 3 — Local visual control center only**, preserving existing APIs, worker, schema, and mock CRM logic. Build a locally accessible web UI (prefer Streamlit unless the repo already has a suitable lightweight frontend) that lets a nontechnical person submit a synthetic lead, observe the real workflow step by step, browse stored canonical objects and mock CRM records, view actual metrics, and demonstrate duplicate replay, needs-review, and transient retry scenarios. Reuse backend APIs; add minimal, authenticated, demo-only read/control endpoints if essential. Clearly distinguish mock data from real integrations. Do not build a full CRM, external signal-generation workflow, real HubSpot integration, or AI features yet. Add tests and setup/demo docs. Finish with exact commands, verified demo steps, test results, and blockers.
