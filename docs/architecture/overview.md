# System architecture

The application screens a prepared Synthea patient collection against one AACT
trial snapshot. It runs as a modular monolith: a FastAPI web service, background
screening processes, a durable review workflow, and PostgreSQL persistence.

```mermaid
flowchart TD
    SF[Synthea FHIR import] --> PI[Versioned patient profiles and search documents]
    AACT[(AACT read-only database)] --> TS[Frozen trial criteria]
    UI[Coordinator workspace] --> API[FastAPI]
    API --> JOB[Persistent screening job]
    TS --> JOB
    JOB --> RET[Hybrid patient retrieval and reranking]
    PI --> RET
    RET --> APP[Shared patient-screening service]
    APP --> RULE[Deterministic rules and optional narrative interpretation]
    RULE --> VALID[Evidence validation and outcome policy]
    VALID --> REPORT[Source-linked screening reports]
    REPORT --> PG[(Application PostgreSQL)]
    PG --> UI
    UI --> REVIEW[Versioned review and confirmed corrections]
    REVIEW --> APP
    EVAL[Offline evaluation] --> APP
```

## Responsibilities

| Package | Owns |
|---|---|
| `domain/` | Validation contracts, source-linked rules, content identity |
| `application/` | Shared patient screening and batch orchestration |
| `trials/` | Frozen trial import and source-linked criteria extraction |
| `patients/` | Synthea FHIR ingestion, normalized evidence and profiles |
| `retrieval/` | Search documents, filtering, hybrid retrieval and reranking |
| `assessment/` | Criterion engine, evidence validation and screening policy |
| `review/` | Durable review, confirmed corrections and reassessment |
| `infrastructure/` | PostgreSQL, environment configuration and telemetry |
| `api/` | HTTP routes and the coordinator interface |
| `workers/` | Command-line interface and background screening execution |

Offline datasets, experiments and error analysis live in `evaluations/`. Tests
exercise supported capabilities rather than development milestones. Production
code does not import evaluation implementations.

## Data and configuration

`DATABASE_URL` identifies application persistence. `AACT_DATABASE_URL` identifies
the read-only trial source. `SCREENING_DATA_DIR` contains:

```text
patients/
    profiles/
    documents.jsonl
    models.json
    manifest.json
trials/
    NCT*-trial.json
    sources/
runs/coordinator/
reports/
evaluations/
```

`TEST_DATABASE_URL` is reserved for isolated integration tests. Local data and
credentials remain outside version control. Runtime configuration is loaded
before command execution; a configured data directory can be outside the source
checkout.

## Assessment contract

The shared `application/screening.py` validates the time context, assesses each
criterion, validates evidence, aggregates findings and constructs a report.
Callers own loading, persistence, cancellation and progress. Coordinator jobs,
review reassessment and criterion evaluation use this service.

Predicate truth, evidence quality, verification, processing status and screening
outcome are separate. `met` means the literal predicate is true. An applicable
exclusion therefore fails screening. Unknowns do not clear exclusions. Narrative
interpretations remain unverified; an existing quotation alone does not prove
its interpretation. Accepting a report does not change clinical findings.

New reports record hashes of the trial, patient profile, prompt, interpretation
schema and configuration, together with assessment time and engine versions.
Actual snapshots and responses must also be retained for replay. Hashes alone
are not an archive, and model responses are not guaranteed reproducible.

## Execution and limitations

The API submits persistent jobs. A background process owns each coordinator job
using a database advisory lock. Partial patient reports survive cancellation or
failure. The review workflow uses PostgreSQL-backed checkpoints and versioned,
idempotent decisions. A single local screening job is active at a time.

AACT criteria without reviewed executable mappings remain narrative requirements.
The rules-only mode leaves them unresolved. Synthea structured records do not
establish every trial requirement; missing evidence remains visible for review.
Retrieval limits and coverage are separate from assessment correctness.

The application currently supports retrospective screening and localhost use.
Organization-scoped authentication and hosted deployment are not implemented.
See the [screening workflow](../workflows/screening.md),
[setup runbook](../runbooks/local-development.md), and
[architecture decision](../decisions/001-modular-monolith.md).
