# ADR 0001: Local PostgreSQL foundation and staged delivery

Status: accepted, 2026-11-17.

The owner asked to start with the first phase, following discussion of the numbered
milestones. This iteration implements Milestone 0; Milestone 1 remains next.

Use the specified Python 3.12, FastAPI, SQLAlchemy 2 and Alembic stack. Use uv with a
committed lockfile and PostgreSQL 16 in Compose. A single database avoids an extra
queue service. The initial inbox schema has durable event identity, JSONB provenance,
UTC timestamps and a queue index; the API does not accept events yet.

Migrations run as a separate one-shot Compose service before the API starts. API
startup never creates tables implicitly. Readiness checks schema revision as well
as database access, so an unmigrated database cannot appear ready.

Only demo/test environments and mock providers are accepted. External writes are
rejected in configuration. No vendor SDK, AI framework, worker placeholder or empty
domain modules are added before they have behavior to implement and test.

Trade-offs: synchronous SQLAlchemy keeps the first implementation understandable;
blocking database routes use FastAPI's thread pool. The readiness revision must be
updated with future migrations. Container image tags are fixed versions but not
immutable digests. Docker/PostgreSQL execution requires local tooling not currently
present in the implementation environment.
