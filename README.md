# SignalFlow

A local GTM engineering system for reviewing leads, approving evidence-backed recommendations, and delivering traceable mock CRM tasks.

**[Download the complete SignalFlow project](https://github.com/PrabhashC/SignalFlow/raw/refs/heads/main/SignalFlow-source.zip)**

The archive contains the source, locked dependencies, migrations, tests, case study, reproducible setup, and saved benchmark and workflow evidence. After extracting it, start with README.md and docs/case-study.md.

## What the project demonstrates

- Point-in-time LeadForge profiles and model-versus-rules review queues at equal monthly capacity.
- Explicit operator approval, a durable outbox, retry recovery, and duplicate-safe mock CRM handoffs.
- An auditable feedback loop with a repeatable local demo.

At equal review slots, day 30 captured more future converters than day 14 in all eight simulated holdouts for both queues. At day 30, logistic regression won four runs against rules and lost four. These results describe simulated ranking performance. The native stack and closed-loop workflow were verified locally, and 90 tests passed.
