# Synthetic acceptance demo

From the repository root, with Docker running:

```sh
docker compose up --build -d
docker compose exec api uv run --frozen python scripts/run_demo.py
```

The API, worker and database are separate processes. Migrations run before the API
and worker start. If a workflow times out, inspect `docker compose logs worker` and
its returned trace URL. Use the API docs at http://localhost:8000/docs to submit and
inspect events manually with `X-API-Key: local-demo-only`.

Expected output on a fresh database:

```text
Normal lead: accepted -> completed; event=<uuid>
Replay: duplicate; logical counts unchanged
Injected transient failure: retry -> completed; task attempts=2
Incomplete lead: needs_review; no CRM actions
Synthetic demo metrics: ...
```

The final counts on a fresh database are 3 events, 2 organizations, 2 contacts,
6 actions, 6 mock records, 6 receipts and 7 acknowledged action attempts; workflows
are 2 completed and 1 needing review. Additional manual submissions change totals.
Fixed fixture keys make reruns safe; the normal lead returns duplicate on later runs.

In the retry event's trace, `action_retry` precedes `action_succeeded`; the follow-up
task has two attempts. In the incomplete event's trace, `review_queued` records
missing evidence; no fabricated contact or sales opportunity is created.

Run the automated suite separately to cover concurrency, permanent failures,
transaction rollback and the external-commit/local-ack crash window:

```sh
TEST_DATABASE_URL=postgresql+psycopg://gtm:gtm_local_demo@localhost:5432/gtm uv run --frozen pytest
```

Tests create/drop isolated databases with random names; the role needs CREATE DATABASE.
Stop the stack with `docker compose down` (data volume preserved).

## Milestone 2 recovery and diagnostics

With the same stack running:

```sh
docker compose exec api uv run --frozen python scripts/run_operations_demo.py
```

This demo intentionally creates a new synthetic event on every run. It checks a
recent worker heartbeat, injects a permanent mock task failure, explicitly requests
retry with `clear_demo_failure=true`, repeats the operator request safely, observes
completion, verifies three CRM mappings, and performs a no-op evidence-based
reconciliation. The original source payload still records the injected failure.
No external service is contacted. Expected output:

```text
Diagnostics: API/database responding; recent worker heartbeat; mock CRM active
Terminal demo failure: explicit retry -> completed; request replay was idempotent
Reconciliation: three verified mappings; no repair or new CRM action needed
Lineage: source event linked to canonical identities, pinned rules and mock entities
```

The PostgreSQL suite separately simulates a crash after external commit, missing
mappings, missing mock records, receipt identity mismatch, stale operator generations,
concurrent recovery calls and a migration over existing Milestone 1 history. These
faults are injected inside tests; the public API does not expose arbitrary database edits.

Use `/v1/diagnostics`, `/v1/workflows`, `/v1/rulesets` and event lineage/reconciliation
endpoints through the API docs for inspection. The local browser control center is described in the Milestone 3 walkthrough. Run the benchmark using the README command for a separate,
disposable measurement dataset.

## Milestone 3 visual control center

```sh
docker compose --profile ui up --build -d
```

Open http://localhost:8501, then follow [the short walkthrough](control-center.md).
Native alternative (with API/worker already running):
`uv run --frozen streamlit run ui/app.py`.

The walkthrough covers all seven M3 acceptance checks: component status; intake and
workflow completion; canonical/decision/mapping inspection; duplicate response and
unchanged logical counts; visible transient retry; grounded needs-review; and SQL
operations totals. Use manual refresh for live state. Tests verify interactions through
FastAPI/PostgreSQL rather than frontend-only fixtures. Run the full suite with the
README's TEST_DATABASE_URL command. The recorded result is 69 passing tests.

Stop native Streamlit with Ctrl-C, or stop the profile stack with
`docker compose --profile ui down`. Docker startup and browser pixel/layout QA remain
unverified here; native UI startup/health and AppTest interactions were exercised.

## Milestone 4 LeadForge

From the repository root, use the locked dependencies to generate the derived data
and evaluate it. Skip generation when the pinned bundle already exists. The bundled
upstream license is copied from the pinned distribution.

```sh
uv sync --frozen --extra leadforge-generation --extra local-postgres
uv run --frozen python scripts/generate_leadforge.py
uv run --frozen python scripts/evaluate_leadforge.py
uv run --frozen --extra local-postgres python scripts/local_stack.py start --ui-port 8502
```

If a frozen evaluation already exists, use its report in `artifacts/leadforge`.
To reproduce independently, pass `--output` with a fresh directory. This preserves
the active queue. Stop the native stack with Ctrl-C in its terminal or run
`uv run --frozen python scripts/local_stack.py stop`. The database is kept under
`.local-data/postgres`.

Open <http://localhost:8502> and select **LeadForge**. Choose a creation cohort and
switch between **Model** and **Rules**. Select a lead to inspect its account, contact
title, day-30 engagement, missing fields and model contributions.

1. Choose a lead within the model review capacity and click **Submit to mock workflow**.
   Refresh until the trace shows the pinned snapshot, owner, and CRM action outcomes.
2. Submit the same lead and scenario again. The response is **Duplicate** with the
   same event ID. Logical action and receipt counts stay unchanged.
3. Select **Transient task failure** and submit. The trace records one retry and one
   successful follow-up task after two attempts.
4. Select **Missing identity evidence** and submit. The run enters **Needs review**
   without planning any CRM actions.

The frozen intermediate-tier holdout contains 1,327 leads across 808 accounts, with
294 positive labels. At 267 reviews per queue, logistic regression captured 72
positive labels (26.97%) and the fit-and-engagement baseline captured 70 (26.22%).
The observed model advantage is 0.75 percentage points, with a paired account-cluster
95% interval of −5.03 to +6.73 percentage points. The report includes results for
each cohort and an unseen-account sensitivity analysis. Reliable day-30 closure
status is unavailable, so the task ranks the published 90-day label. This is
simulated evidence. Conversion lift or faster conversion requires a prospective pilot.

## Milestone 6 paired report

Select **Paired report** in the control center for the eight-run summary and
an individual run selector. The comparison table shows both budget policies,
monthly allocations and paired intervals. Expand the supporting sections for
capacity sensitivity, timing, and the historical seed-42 reference. The
summary and individual reports are downloadable as JSON.

The run order and seeds are recorded in `config/leadforge_paired_seeds.json`.
The seven new pairs reuse the frozen Milestone 5 generator settings and each
pair’s histories are shared across both benchmark definitions. Run 1 reuses
the saved Milestone 5 populations. From the repository root:

```sh
uv sync --frozen --extra leadforge-generation
uv run --frozen --extra leadforge-generation python scripts/evaluate_leadforge_paired.py --all
```

The script verifies and reuses completed timing bundles in
`artifacts/leadforge-paired` and writes the aggregate from the saved reporting
rows after verifying all eight pairs. The paired intervals compare the model
with rules within each run. The cross-run ranges describe seed sensitivity.
The day-14 and day-30 comparison measures simulated ranking at two scoring
policies. Estimating the effect of sales action requires a prospective pilot.

## Milestone 7 Lead Intelligence 360

Start the local control center, then open **LeadForge**, select a lead and turn
on **Open Lead Intelligence 360 profile**. Inspect the linked account and
contact, the timeline of individual source records, model and rules scores,
and fields the dataset does not provide.

The **Lead Intelligence 360** page also accepts a dataset and lead ID directly.
Try `lead_000009` in the published day-30 bundle, or `holdout:lead_000001` in
the Run 1 timing holdout at day 14 and day 30. The timing snapshot shows
eligibility and scores using the frozen model when eligible. The published
bundle has scores for the published holdout queue. Other leads in that bundle
show their evidence and an absent score explicitly.

The authenticated demo profile API is
`GET /v1/leadforge/profile?dataset=leadforge-day30-v1&lead_id=lead_000009&day=30`.
Evidence references combine the source file fingerprint and row position.
Source timestamps serve as availability timestamps in these simulated histories.
The profile includes engagement at the cutoff and omits later events and
evaluation outcomes. Account and contact links require exact source IDs.
Missing or contradictory links are surfaced for review. Some timing activity
rows provide only the activity timestamp.

## Milestone 8 Sales Decision Workbench

Open **Sales Workbench** and choose an acquisition month in the Run 1 holdout.
The default is day 30 at 20% per month. Switch to day 14 or change capacity
to 10%, 30%, or **Equal monthly slots**. Compare rank, score, slot use, and
overlap for both methods. Lead ID and selection filters affect the display.

Select a ranked lead to replay both cutoffs and inspect evidence added by day 30.
Enter a cohort lead ID in the replay field to inspect a lead that became
ineligible. For example, `holdout:lead_000001` is eligible at day 14 and
ineligible at day 30. The historical replay shows eligibility without
conversion outcomes. See **Paired report** for outcome reconciliation.

To exercise the saved decision flow, select a lead, provide a reason, and save
**Select**. Choose a different lead, choose **Override**, identify the active
decision it replaces, and save with a reason. Refresh and check **Decision
history** for the actor, timestamp, snapshot, ranking policy, and replacement
link. Select **Defer** to release an active slot. A cohort uses one active
cutoff and capacity policy at a time. Defer its active selections before
switching that policy. The actor is the identity of the authenticated local
demo operator. Review decisions do not enqueue CRM work.

## Milestone 9 Next Best Action

In **Sales Workbench**, save a selection for a ranked lead. With that lead
open, use **Next best action → Generate proposal**. Inspect the rationale,
missing information, and evidence records linked to the selected snapshot.

Use **Edit proposal** to update the action draft or its citations. Save the
revised draft, then approve its new revision with a reason. The audit history
records the original recommendation, the edit, and the exact approved action
payload. Select another lead and reject its proposal to see a separate decision
history. Reconsidering a dismissed proposal on the same snapshot requires an
explicit reason. Removing the selection prevents further approval.

The current recommendation policy is deterministic and uses simulated
point-in-time evidence. Thin evidence produces a request to verify missing
information. Approval records a local operator decision and creates no CRM
task or communication.

## Milestone 10 Durable CRM handoffs

In **Sales Workbench**, generate and approve a proposal for a selected lead.
Under **Mock CRM handoff**, choose **One-time failure** and click **Dispatch
approved task**. The approval and outbox intent are saved together. Approval
on its own creates no task.

Refresh the backend state to see the delivery status and attempts. Open
**Show handoff trace** to inspect the approved revision, snapshot, ranking
policy, assignment rule, retry, and mock receipt. **Replay dispatch** returns
the existing handoff. Use **CRM Handoffs** to inspect tasks independently of
the current review selection and record task completion with a reason.

The local task is due two days after dispatch. The worker records one overdue
audit entry for a delivered task that passes its due date. If routing cannot
assign an owner, the handoff enters review without an outbox action. The
existing reconciliation endpoint can recover a committed mock receipt when
the local acknowledgement is missing. The existing retry operation can reset
a failed delivery, including clearing a demo fault. Task completion and
overdue status are local, and all delivery uses the mock CRM.

## Milestone 11 Closed-loop feedback and evaluation

In **CRM Handoffs**, expand **Operator feedback and audit events** on a
delivered mock task. Feedback records usefulness and the reason as a
separate observation. Repeated submissions with the same request ID
return the saved observation. The API accepts late-arriving feedback with
an earlier observation timestamp and retains both observation and receipt
times. Neither task completion nor feedback changes the frozen ranking.

Open **Feedback & Evaluation** for timestamped local workflow counts.
Approval divides approved proposals by terminal dispositions among proposals
created in the selected window. Override divides overrides by all review
decisions in the window. Delivery uses handoffs created in the window.
Completion divides completed tasks by delivered tasks. Retry divides handoffs
with a retry event by queued handoffs, with the total retry events reported
separately. Duplicate prevention divides recorded dispatch replays by initial
handoffs plus those replays. Approval-to-receipt measures time to the first
local receipt acknowledgement or reconciliation among deliveries with that
evidence. The view explicitly counts pending dispositions, missing receipts,
incomplete tasks, and delivered tasks without feedback. The source IDs
and proposal inspection link the counts back to their records.

The saved benchmark uses the eight frozen LeadForge seed pairs and the same
eligible leads and review budgets within each comparison. The local workflow
metrics describe mock tasks. This demo reports no operational baseline
comparison. Estimating real conversion lift or sales ROI requires a
prospective pilot with a comparable baseline and recorded outcomes.

### Repeatable closed-loop demo

From the repository root with the saved LeadForge Run 1 artifacts available:

```sh
uv sync --frozen --extra local-postgres
uv run --frozen --extra local-postgres python scripts/run_closed_loop_demo.py
```

Each invocation starts a fresh disposable PostgreSQL database, runs the pinned
fixture, and removes that database on exit. Run it again to reset the demo.
The running control center's database is independent. The script tests profile,
queue, recommendation, approval, rejection, override, mock recovery, completion,
and feedback. It verifies the expected counts, reads the saved benchmark, and
checks that the before and after ranking and profiles match. It writes the
latest run to `artifacts/closed-loop-demo/report.json`. Use `--output` to keep
separate copies. Counts and rates are reproducible. Actual timestamps, latency,
and event IDs vary by invocation.
