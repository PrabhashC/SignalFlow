# ADR 0003: Evidence-based recovery, immutable rule snapshots and local diagnostics

Accepted: 2026-11-18. Scope: Milestone 2 only; no frontend, real CRM, AI or outreach.

## Recovery and concurrency

Retain short PostgreSQL transactions and `SKIP LOCKED` claiming. Action consumers
now lock a workflow before its dependent actions. Operator operations lock inbox →
workflow → actions, preserving the event consumer's ordering. Operator workflow locks
use `FOR NO KEY UPDATE`: operator-request/audit foreign keys need key-share locks,
which would otherwise risk lock-conversion deadlocks. Refresh locked state before
checking generation. Unrelated workflows continue when one is locked.

Store unique operator request keys with a digest of event, operation and body and the
original result. This makes retrying the operator HTTP call safe as well as retrying
its underlying workflow. An optimistic workflow generation rejects stale/concurrent
commands. Operators cannot requalify completed/rejected/review workflows through retry.
Lifetime attempts remain intact; new `attempts_in_cycle` counters bound each explicit
recovery cycle. Stable source/action keys and completed actions remain unchanged.

Explicitly clearing synthetic faults edits only retryable outbox payloads and creates
an audit entry; original source JSON stays intact. These mutations require the local
demo environment and API key. They are not production authorization or generic edits.

## Reconciliation and mappings

Typed mapping metadata links provider/entity key to canonical UUID and last verified
acknowledgement. Reconciliation compares mock receipt + object + action kind + stable
external identity. It repairs only supported local acknowledgements/mappings, without
executing a CRM action. Missing/conflicting evidence flags failure; it never invents
remote success or recreates an absent object. It is explicit per-workflow, not a
scheduled global reconciliation job. Independently failing remote infrastructure is
still outside the shared-database mock's test coverage.

## Rules, lineage and migration

New events pin the API's validated rules at acceptance, before queuing. The version,
digest and snapshot are persisted and registered; changing content requires a new
version. Restarts cannot silently change queued decisions. Legacy snapshots are
preserved, including historical version reuse; new conflicting registrations require
a fresh version label. Legacy pending events without snapshots pin worker rules at
their first successful evaluation. There is no historical requalification API yet.

Migration 0003 preserves existing decisions, attempts and snapshots, backfills typed
mapping keys where safely parseable and leaves `verified_at` null until verified.
Historical replay counts cannot be reconstructed, so counters explicitly start at M2.
Lineage connects each event/workflow to canonical records, their first-seen event,
pinned decision rules and mock mappings without returning raw payloads.

## Diagnostics and measurement

Use authenticated SQL-backed diagnostic endpoints in place of a dashboard for M2,
as allowed by the revised roadmap. Workers persist heartbeats, not guessed liveness.
Report current queues/failures/review, windowed completions/retries/latency, duplicate
prevention and configured mock/rules status. A stale heartbeat is uncertainty, not a
claim that a worker died. There is no production alerting/heartbeat retention policy.

Benchmark isolated synthetic data with explicit sample size, hardware, retry settings,
transport and cost exclusions. The in-process API/threaded-worker benchmark is separate
from the real HTTP/two-process acceptance demos. Zero mock provider fees are not zero
total operating costs or a financial ROI claim. Milestone 3 will layer a local UI on
these APIs; no additional infrastructure is introduced here.
