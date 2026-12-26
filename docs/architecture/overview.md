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
    API --> ASSIST[Read-only patient assistant]
    PI --> ASSIST
    REPORT --> ASSIST
    ASSIST --> QA[Optional Claude answer with validated source identifiers]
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

## Module naming

Module filenames describe their responsibility so editor tabs distinguish the
live application from offline evaluation:

| Module | Purpose |
|---|---|
| `api/app.py` | FastAPI application factory and review endpoints |
| `api/screening_routes.py` | Coordinator workspace and screening HTTP endpoints |
| `api/assistant_routes.py` | Patient-assistant HTTP endpoints |
| `workers/screening_jobs.py` | Screening job storage and execution |
| `application/patient_assistant.py` | Patient evidence retrieval and AI answers |
| `application/screening.py` | Shared patient assessment service |
| `domain/criteria.py` | Core criteria and rule contracts |
| `evaluations/experiments/assessment_adapter.py` | Adapt benchmark cases to the assessment engine |
| `evaluations/experiments/run_evaluation.py` | Execute offline evaluation runs |
| `evaluations/datasets/criterion_annotations.py` | Prepare criterion annotation datasets |
| `evaluations/datasets/annotation_review.py` | Synthetic review reference cases and provenance |

Use `pixi run evaluate` for offline evaluation. HTTP URLs and the coordinator
page filename remain the same.

## Data and configuration

The patient assistant loads one versioned profile by a validated patient ID.
It checks selected facts against their source quotes and imported claim IDs.
Overview requests diversify by concept and record type. An optional screening
job contributes selected criterion fields from the matching patient's report.
Claude selects up to 12 supplied evidence IDs. The server rejects unexpected
fields and unknown IDs, then formats cited statements from the records.
Conflicting facts and unverified screening outcomes receive review notices.
Retrieval and source selection can still omit relevant information.
The assistant cannot write records or change screening decisions. Questions are
independent and are not persisted as chat history. Its existing Anthropic
configuration is shared with screening; record viewing needs no model call.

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
