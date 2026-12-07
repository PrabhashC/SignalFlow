# LeadForge scoring timing and review capacity

Milestone 5 tests how much a sales team could learn by reviewing leads on day 14
or day 30, while the leads are still open. Validation selected **day 30** at the
primary 20% review capacity. On the independent holdout, the day-30 model captured
357 future positives compared with 344 for the rules queue. The paired 95%
interval includes zero. At the 10% capacity on day 30, the rules queue captured
more positives than the model.

## How the experiment works

The Milestone 4 public derivative lacks complete closure times. The timing
generator records the actual terminal transitions from LeadForge 1.0.0,
including closed-lost leads that never reached an opportunity. It checks the
events against terminal stage, conversion labels, conversion timestamps and
opportunity closures where an opportunity exists. This adds an export for the
experiment without changing the simulator’s transition logic.

Each scoring snapshot uses engagement from lead creation through the cutoff.
Closure at or before the cutoff makes a lead ineligible. A positive label
requires a win after the cutoff and through day 90, inclusive. The model
uses the existing feature allowlist, and the rules use the existing fit and
engagement weights. Source IDs are used to join records and check account
overlap. Terminal events and labels are kept out of model inputs.

Development uses seed 43 and acquisition days 0–269. Training covers days
0–119 and validation covers days 210–269. Holdout uses an independently generated
population with seed 44 and acquisition days 365–729. No account identities
overlap development and holdout. The code verifies label maturity before the next
scoring period. For the earliest cutoff, the last training label matured on
July 28, 2024, before validation scoring began on August 12. The last validation
label matured on December 25, 2024, before holdout scoring began on January 14,
2025.

Both logistic regressions selected C = 1 during validation. Model precision at
20% was 19.69% on day 14 and 23.73% on day 30. The script freezes the fitted
models and the primary scoring day before generating the holdout. Each cutoff
has its own eligible set, which both ranking methods share. Review capacity is
rounded up per creation month, using source-row order for ties.

## Held-out results

The holdout has 6,500 leads across 13 creation-month cohorts. The partial first
and last months are included.

| Cutoff | Eligible leads | Eligible accounts | Already won | Already lost | Future wins among eligible |
|---|---:|---:|---:|---:|---:|
| Day 14 | 6,044 | 1,949 | 11 | 445 | 1,407 (23.28%) |
| Day 30 | 5,621 | 1,925 | 19 | 860 | 1,399 (24.89%) |

By day 30, a further 423 leads had closed since the day-14 cutoff, including
8 wins and 415 losses. The higher day-30 positive share reflects the changed
eligible pool. It does not measure the effect of waiting to act.

| Cutoff | Capacity | Reviews per queue | Model precision and positives | Rules precision and positives | Model minus rules (pp) | Paired 95% interval (pp) | Median days to win, model / rules |
|---|---:|---:|---:|---:|---:|---:|---:|
| Day 14 | 10% | 612 | 31.37% / 192 | 29.74% / 182 | +1.63 | −3.12 to +6.16 | 51 / 54.5 |
| Day 14 | 20% | 1,215 | 27.33% / 332 | 26.58% / 323 | +0.74 | −2.52 to +3.81 | 54 / 54 |
| Day 14 | 30% | 1,820 | 26.32% / 479 | 26.15% / 476 | +0.16 | −2.29 to +2.62 | 55 / 56 |
| Day 30 | 10% | 567 | 33.51% / 190 | 34.57% / 196 | −1.06 | −5.43 to +3.59 | 36 / 38 |
| Day 30 | 20% | 1,128 | 31.65% / 357 | 30.50% / 344 | +1.15 | −1.97 to +4.66 | 36 / 38 |
| Day 30 | 30% | 1,693 | 29.95% / 507 | 29.00% / 491 | +0.95 | −1.38 to +3.42 | 38 / 38 |

The intervals resample accounts jointly across the two frozen queues at each
cutoff. Differences use unrounded precision. Median days to win are measured
from scoring, among selected positive leads only. Day 14 scores 16 days earlier
by design, and the selected positives can differ across cutoffs. These timings
describe observed lead time in the simulation. A prospective pilot is needed to
estimate whether earlier sales action changes outcomes.

## Reproduce

Run from the repository root. Choose a fresh output directory on each rerun
to preserve prior results.

```sh
uv sync --frozen --extra leadforge-generation
uv run --frozen --extra leadforge-generation python scripts/evaluate_leadforge_timing.py
```

The default output is `artifacts/leadforge-timing/v1`. The run writes date and
file-hash evidence to `freeze.json` and `report.json`, along with its local
feature tables, terminal events and fitted models. The committed
`config/leadforge_timing_protocol.json` pins the generator version, source code
hashes, seeds, calendar, capacity and selection policy.
