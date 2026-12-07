# ADR 0002: Transactional planning and independent mock CRM receipts

Accepted: 2026-11-17.

Use PostgreSQL for inbox/outbox durability and `SKIP LOCKED` claiming. Keep business
normalization, qualification and routing outside HTTP handlers and vendor adapters.
Use separate API and worker processes from one codebase, with no additional broker.

Keep first-pass qualification, routing and rule provenance together in a one-to-one
`workflow_runs` row rather than creating separate qualifications/ownership tables.
Store the full rules snapshot, version and digest. Store every decision and action
transition in ordered audit entries. UUID event/workflow IDs coincide. Further
versioned decisions can be normalized into separate tables when re-evaluation exists.

Use TOML for the demo rules instead of the suggested YAML: Python 3.12 includes
`tomllib`, so this avoids another parser dependency. No AI interface is scaffolded
because AI has no function in this deterministic slice.

Event identity is `(source, external_event_id)`; an optional Idempotency-Key must match
the external ID. Different validated payload under a reused key is HTTP 409. Canonical
domain/email uniqueness plus ordered advisory locks prevent absent-row creation races.
Name-only records and contact/company conflicts go to review. No fuzzy auto-merge.

Use independent mock CRM transactions with no FK into local workflow state. Persist
unique action receipts and stable entity IDs. This makes the external-commit/local-ack
crash window testable without a network service. Mock canonical snapshots are first-write
wins: updates and contact moves require later reconciliation policies. Company/contact
objects are canonical; follow-up tasks belong to individual qualified source events.

Hold the action row lock while calling the short local mock. Preserve ordering by
blocking actions until their predecessors succeed; cancel dependents on terminal
failure. This keeps the vertical slice understandable. Real remote adapters will
need timeouts and a documented lease/reconciliation policy before integration.

Synthetic fault injection is explicit input (`demo_failure`) and affects the task
only. It is not a production API feature. No external writes, paid services, email or
real opportunities are implemented. The shared DB mock cannot prove behavior against
an independently failing CRM service. Terminal failures are inspectable; reprocessing
controls remain Milestone 2 work.
