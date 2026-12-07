# ADR 0004: Streamlit as an HTTP-only local operator interface

Accepted: 2026-11-18. Scope: Milestone 3 only.

Use the roadmap's default Streamlit instead of introducing a second application
framework or publishing a hosted site. One shared Python environment/image keeps
installation and Compose simple, at the cost of larger API/worker images from UI
libraries. Dependencies are locked. The optional Compose `ui` profile adds the UI
process without changing the default backend-only startup. Streamlit telemetry is
disabled and native/browser ports bind to loopback.

Keep all processing, validation, qualification, identity, routing, CRM state and
persistence authoritative in FastAPI/worker/PostgreSQL. The UI only calls authenticated
HTTP APIs through a small local-origin client with timeouts, no redirect following,
no environment proxy forwarding and sanitized errors. Credentials stay server-side.
No database connection or business rule is replicated in Streamlit.

Extend the existing API with a closed read-only record catalog/projection service.
Use fixed resources/fields, bounded pagination, optional event scoping, raw-payload
omission and contact redaction. Qualification/assignment projections are labeled as
persisted workflow fields, and unimplemented signal/opportunity models remain empty.
Mock objects come from the existing mock tables and expose their actual mapping links.
No schema migration, new CRM, data discovery, AI or outbound messaging is needed.

Use manual refresh rather than a polling loop. Explicit user actions alone submit or
replay events. Session state preserves the exact attempted body/timestamp for safe
replay, not a second copy of workflow decisions. Display accepted/duplicate responses
separately from observed completion and compare real before/after counts. Scenario
controls require backend readiness/demo metadata; fault injection is also gated on
the backend. Operator recovery mutations remain API controls rather than expanding
this milestone's UI scope.

Validate UI interactions with Streamlit's official AppTest harness and real API/DB
integration tests, plus native server startup/HTTP checks. Reference:
[Streamlit AppTest](https://docs.streamlit.io/develop/api-reference/app-testing/st.testing.v1.apptest).
Browser layout QA remains a separate check: the browser automation host was unavailable.
No substitute screenshot or hosted deployment is presented as verified.
