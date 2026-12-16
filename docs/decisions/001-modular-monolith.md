# Decision 001: A modular monolith for Synthea-to-AACT screening

Status: accepted.

The application needs clear boundaries between data import, candidate retrieval,
criterion assessment, durable review, persistence and HTTP execution. These
capabilities share a deployment and a small local workload.

Use feature packages inside one Python application, one application PostgreSQL
store, and a separate read-only AACT connection. Keep offline evaluation outside
production modules. Keep test fixtures and recorded model responses in tests,
not in executable application code.

The shared patient-screening service owns the assessment contract. Transports and
workers own IO, job lifecycle, progress and persistence. Shared domain primitives
have no infrastructure dependencies.

No independent services or additional agent runtimes are needed for the current
workflow. Source entry points use their canonical module paths and the installed
`clinical-screening` command. Dependency changes must update the Pixi lockfile.
