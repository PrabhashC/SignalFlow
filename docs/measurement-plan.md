# Engineering measurement and pilot plan

All current fixtures, CRM records and metrics are synthetic engineering evidence.
No customers, commercial opportunities, conversions, labor savings or revenue are claimed.

## Recorded Milestone 2 baseline — 2026-11-18

Source: [raw JSON](benchmarks/milestone2.json). Reproduce with `scripts/benchmark.py`
and a PostgreSQL role permitted to create an isolated disposable database (README).

| Measurement | Recorded result |
|---|---:|
| Unique synthetic events / replay submissions | 40 / 40 |
| Worker service threads | 4 |
| Total measured ingestion/replay/processing/recovery time | 0.558 s |
| Completed events per second across that interval | 71.70 |
| Completion latency mean / p50 / p95 | 0.335 / 0.337 / 0.473 s |
| Final completed workflows | 40 / 40 |
| Logical duplicate events / CRM objects | 0 / 0 |
| Canonical organizations / contacts | 20 / 20 |
| Mock CRM records / successful action receipts | 80 / 120 |
| Acknowledged action attempts | 125 |
| Injected transient / permanent task failures | 4 / 1 |
| Explicit operator recoveries | 1 |
| Operator recovery service time (no human delay) | 0.0098 s |
| External provider fee per event | USD 0 (mock only) |

Runtime: Python 3.12.16, PostgreSQL 16.2,
Darwin arm64, 10 logical CPUs.
Configuration: bundled `demo-v1` rules (digest recorded in JSON), retry base **0.01 s**,
max 3 attempts per cycle, 0.005 s idle sleep in benchmark threads. Ordinary worker
retry defaults remain 1 s; the separate-process demos exercised those defaults.
Two events share each company/contact; every qualified inquiry has its own task.
The last event deliberately fails permanently and is explicitly retried with its
injected fault cleared. The four transient faults succeed on their next attempt.

Limits: one small, warm local sample; FastAPI TestClient runs in-process and worker
services run in threads. No real CRM, network latency, Docker, saturation test,
independent service failure or production workload was measured. These numbers are
a reproducible correctness/performance baseline, not capacity/SLA commitments.
Completion latency includes queuing from database receipt; the total interval also
includes replay submissions and the deliberate recovery. USD 0 covers mock provider
fees only, excluding compute, storage, engineering labor and infrastructure costs.

## Operational measurements

`/v1/metrics` reports event/entity/action/receipt totals, workflow/action statuses,
acknowledged attempts, post-M2 replay prevention and mean completed latency.
`/v1/diagnostics` adds windowed p50/p95 completion latency and throughput, recent
retries, queues, terminal failures/review, worker heartbeat freshness and active
adapter/rule metadata. Empty percentile samples return null. Window rates divide
completions by the requested observation window, not by inferred system uptime.
Missing heartbeat means not recently observed; it does not prove a dead worker.

Counters measure committed observations: rolled-back crash attempts are absent from
local attempt totals; independent mock attempt/receipt state supplies additional
recovery evidence. Pre-M2 duplicate submissions cannot be reconstructed. Traces/audit
show why an event was rejected/reviewed, retried, reconciled or manually recovered.

## Next evidence

Milestone 3 should expose these actual measurements in the local control center.
Future reliability benchmarking can add larger samples, sustained workloads and
multiple independent worker processes, recording resource use and confidence limits.
Routing/qualification precision needs representative labeled positive/negative cases;
the current happy-path benchmark is not a commercial-quality classifier evaluation.

Financial ROI requires an authorized pilot, measured process baseline, sample size,
actual operating costs and attribution limits. Zero mock fees are not proof of a
financial return. No business benefit has yet been measured.
