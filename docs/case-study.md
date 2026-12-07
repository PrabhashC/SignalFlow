# SignalFlow | A lead-review workflow with an audit trail

## The problem

A sales team can review only so many leads each month. It needs a ranking that
works at that capacity, evidence for each recommendation, and a way to carry an
approved task into the CRM without losing it or creating duplicates. SignalFlow
tests that workflow with synthetic inbound inquiries and a pinned LeadForge
simulation. It takes a lead from intake or import through a point-in-time profile,
a ranked queue, operator review, an evidence-backed recommendation, an approved
mock CRM task, and recorded feedback.

**The result.** At equal monthly review capacity, scoring on day 30 captured more
simulated future converters than scoring on day 14 in all eight held-out runs,
for both the model and the rules. The model’s edge over rules depended on the
cutoff. At day 30 and equal slots, it won four runs and lost four. Separately, the
mock workflow recovered from a one-time delivery failure and completed one task
after a dispatch replay. [Benchmark results](leadforge-results.md) · [Workflow evidence](evidence/closed-loop-demo/report.json)

## What was built and why

```mermaid
flowchart LR
  A[Inquiries and frozen LeadForge snapshots] --> B[Profile and review queue]
  B --> C[Operator selection and recommendation]
  C --> D[Approval of an exact payload revision]
  D --> E[Durable outbox]
  E --> F[Worker and mock CRM receipt]
  F --> G[Task outcome and feedback]
  G --> H[Operational evidence]
  B --> I[Separate offline benchmark]
```

| Decision | Reason |
|---|---|
| Reuse FastAPI, PostgreSQL, Alembic, scikit-learn, and Streamlit | These components cover API contracts, storage, migrations, model fitting, and a local UI. The project code focuses on workflow behavior and evaluation. |
| Use PostgreSQL for the inbox, outbox, and audit trail | One local database can atomically save review and dispatch state. A separate worker claims due actions, applies bounded backoff, and uses a stable idempotency key at the CRM boundary. |
| Keep CRM delivery behind an adapter | The mock adapter commits its receipt independently. The demo can exercise lost acknowledgements, reconciliation, and retries with a disposable store. |
| Require a saved review decision and explicit approval | A ranking supplies evidence and a proposal. Dispatch requires the exact approved revision and an eligible selection. Edits require new approval. |
| Use deterministic recommendation logic | The inputs are structured, point-in-time synthetic records. Rules give the demo an inspectable evidence path. An extraction model would need a demonstrated need and a separate test on suitable source text. |

HubSpot and LLM provider adapters stayed outside this milestone. The clean
verification exercised the default mock CRM and deterministic recommendation
path. A developer account, real data, or external publishing requires project
owner approval. [Architecture](architecture.md) · [Demo walkthrough](demo.md)

## What the ranking experiment measured

The frozen LeadForge v1 intermediate-tier study used eight preselected seed pairs.
Each pair used a separate simulated development and holdout population. Training
fit preprocessing and model weights. Validation selected regularization and the
scoring day before the holdout was opened. Label-maturity checks and explicit
day-14 and day-30 feature cutoffs excluded future activity from scoring. The
comparison ranked leads open at each cutoff by future wins through day 90, at
20% monthly review capacity or equal slots drawn from the smaller monthly
allocation. The rules queue used the same eligible leads and capacity at each
cutoff. [Protocol](../config/leadforge_timing_protocol.json) · [Seed plan](../config/leadforge_paired_seeds.json)

| Held-out result | Day 14 | Day 30 |
|---|---:|---:|
| Model wins / ties / losses versus rules at equal monthly slots | 5 / 2 / 1 | 4 / 0 / 4 |
| Median model-minus-rules precision across seeds | +1.15 pp | +0.04 pp |
| Run 1 model captures at 1,128 slots | 311 | 357 |
| Run 1 rules captures at 1,128 slots | 311 | 344 |
| Run 1 paired 95% interval for model minus rules | −3.21 to +3.08 pp | −1.97 to +4.66 pp |

At equal slots, day 30 captured a median of **31 additional wins with the model**
and **46 with rules**. These are outcomes under two simulated ranking policies,
with different pools of open leads and different observed lead times. They
cannot establish the effect of waiting to contact a lead. Run 1’s two intervals
illustrate the uncertainty around the model-versus-rules gap. [Saved eight-run summary](evidence/leadforge-paired/summary.json) · [Run 1 report](evidence/leadforge-paired/run-01/report.json)

## What the workflow demonstrated

The pinned end-to-end fixture generated three review decisions, including one
override, and two proposals, with one approval and one rejection. The approved
proposal created one assigned mock task. One transient failure was recovered.
Replaying the approval reused the handoff and created no second task. The
operator completed the task and recorded two feedback observations. The queue,
profiles, and approved payload matched their pre-feedback state. These counts
describe one controlled demo, with explicit denominators rather than estimates
of team adoption or production reliability. [Pinned fixture](../fixtures/closed_loop_demo.json) · [Saved operational report](evidence/closed-loop-demo/report.json)

## Clean setup and operating evidence

I verified the native stack in a fresh source copy with a new virtual
environment and a separately initialized database. The locked install used a populated
local package cache. The API, PostgreSQL, worker, and Streamlit started on
isolated ports. The intake and recovery demos passed, including a terminal
mock fault followed by explicit retry. All **90 tests passed**. Regeneration
matched the historical benchmark, all eight paired reports and rows, and the
aggregate. The closed-loop fixture reproduced the saved counts and rates.
The Docker path and external adapters were outside this verification.
[Verification record](evidence/case-study-verification.json)

One clean macOS arm64 closed-loop run took **2.84 seconds** wall time.
The timing command reported **329 MiB** maximum resident set size.
This includes creating and tearing down the disposable database and excludes
dependency installation and benchmark generation. That run recorded
**0.137 seconds** from approval
to receipt for its single mock task. These are local fixture measurements.
The run made zero billable provider calls. Hardware, electricity, hosting,
and operator time were unmeasured.
[Measurement and workflow counts](evidence/case-study-verification.json)

## Reproduce the demo

From the repository root, install the locked dependencies, generate the pinned
artifacts, and run the closed-loop fixture. The macOS native workflow below uses
Python 3.12 and the local PostgreSQL extra. The artifact commands write to new
directories. Use a fresh source copy for a full rebuild.

```sh
uv sync --frozen --extra local-postgres --extra leadforge-generation
uv run --frozen --extra local-postgres --extra leadforge-generation python scripts/generate_leadforge.py
uv run --frozen --extra local-postgres --extra leadforge-generation python scripts/evaluate_leadforge.py
uv run --frozen --extra local-postgres --extra leadforge-generation python scripts/evaluate_leadforge_timing.py
uv run --frozen --extra local-postgres --extra leadforge-generation python scripts/evaluate_leadforge_paired.py --all
uv run --frozen --extra local-postgres python scripts/run_closed_loop_demo.py
```

Start the native stack with
`uv run --frozen --extra local-postgres python scripts/local_stack.py start --ui-port 8502`.
In the UI, open **LeadForge** for profile evidence, **Sales Workbench** for
review and approval, **CRM Handoffs** for delivery, and **Feedback & Evaluation**
for operational counts and benchmark evidence. The disposable fixture writes a
saved report. To populate the live metrics, exercise the flow in the running UI.
[Detailed demo and reset steps](demo.md#milestone-11-closed-loop-feedback-and-evaluation)

## Limits and pilot design

The benchmark uses synthetic labels and an intermediate difficulty tier.
The mock workflow exercises engineering behavior under controlled faults.
A real pilot would need an approved account and data scope, a documented
existing review process, and prospective comparison groups with the same
capacity. Measure adoption, time spent reviewing, handoff reliability, and
commercial outcomes with an agreed attribution window. Estimate financial
impact only after measuring incremental costs and outcomes. [Measurement plan](measurement-plan.md)
