# LeadForge evaluation and mock routing

The published LeadForge generator uses a short acquisition calendar. SignalFlow
pins LeadForge 1.0.0, the intermediate tier, seed 42 and 5,000 generated leads.
The derivative extends the acquisition offset from 0–29 to 0–364 days. The pin
records the exact generator function change and hashes the exported files.
The generation command verifies the derivative against that pin.

Day 30 is the scoring cutoff and the label window is 90 days. The chronological
split has two embargoes. Training labels mature before validation starts scoring,
and validation labels mature before test starts scoring. Logistic regression
preprocessing is fitted on training rows. Validation selects regularization.
The test rankings use the frozen model and the configured fit-and-engagement
baseline, both at a per-month ceiling of 20% and a stable source-row tie break.
The paired account bootstrap accounts for multiple leads per account conditional
on these queues. Some accounts recur across splits, so the report also reranks
the subset of test leads from accounts absent from training and validation.

The control center uses the existing API, worker and mock CRM. The model review
cutoff grants access to an explicit demo submission. Actual routing and action
planning remain under the existing qualification rules. The bundle lacks
verified domains and contact emails. The workflow adapter transparently maps
consistent source identities to reserved `.example` aliases and supplies synthetic
US consulting inputs so operators can exercise the existing routing path. The
same lead and scenario replay the same event. A missing or inconsistent identity
withholds the aliases and goes to review. The three scenarios use distinct event
keys so an operator can demonstrate them independently.
