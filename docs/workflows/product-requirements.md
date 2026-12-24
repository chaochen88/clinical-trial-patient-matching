# Product requirements

## Purpose

Help trial coordinators identify potentially suitable patients from a Synthea
collection for a selected AACT trial, with enough dated source evidence to review
each result. A screening result is not a definitive eligibility or enrollment
decision.

## Supported data

- Synthea FHIR R4 bundles, imported into versioned patient profiles and search
  documents with an explicit assessment cutoff.
- AACT PostgreSQL trial metadata and eligibility criteria, read without modifying
  the registry database and frozen for each screening run.
- Reviewed trial JSON snapshots for reproducible screening and rule mappings.

## Coordinator workflow

1. Select an AACT trial or a prepared snapshot and a candidate limit.
2. Start screening and inspect persistent job progress.
3. Review patient-level outcomes, individual criteria, source references and
   unresolved questions.
4. Export reports as CSV. Use the durable review API/CLI to record confirmed
   corrections, reassess affected evidence and accept a report version.

The web workspace currently handles screening and result inspection. Durable
correction/review endpoints and CLI commands are available separately; a complete
correction editor is not yet part of the web interface.

## Functional requirements

- Import Synthea without adding fictional evidence or interpreting an absence of
  records as a negative finding. Preserve timestamps, units, assertions, conflicts
  and source provenance.
- Separate AACT storage from application jobs, reports, checkpoints and reviews.
- Search patient evidence using lexical and embedding retrieval plus reranking.
  Pin model revisions and expose candidate limits and search coverage.
- Evaluate supported numerical, temporal and Boolean rules deterministically.
  Use optional structured narrative interpretation with bounded repair attempts.
- Apply inclusion/exclusion polarity once. Separate predicate truth, evidence
  quality, verification and processing status from screening outcomes.
- Preserve unknown and conflicting evidence; report failures and incomplete work.
- Persist job state, completed patient reports and immutable assessment versions.
  Cancellation must prevent final publication while preserving completed work.
- Require explicit, version-bound human review actions. Confirmed corrections
  record provenance; accepting a report does not override clinical findings.
- Use the same patient-screening service for coordinator jobs, review reassessment
  and engine evaluation.
- Provide a read-only patient assistant for EHR summaries, specific record lookup,
  and explanations of a selected patient's screening report. Preserve source
  dates, identifiers and quotes; AI statements must reference supplied evidence.
  Missing records must not become negative diagnoses. Source-record viewing must
  work without AI credentials, and generated answers must be clearly labeled.

## Quality requirements

- Local setup is documented and reproducible through Pixi and Docker PostgreSQL.
- Application data and secrets stay outside Git. Error responses do not disclose
  record narratives, credentials or provider request payloads.
- Tests cover polarity, source fidelity, time/number boundaries, missing/conflicting
  evidence, cancellation, recovery and idempotent review.
- Evaluation reports correctness, unsafe clearances, completion, evidence fidelity,
  patient-separated uncertainty, latency and model usage. Evaluate candidate recall
  independently from criterion accuracy.
- Full collection/index/configuration snapshots are required for complete run
  replay; the existing patient-report manifest is only one part of that contract.

## Acceptance criteria

A coordinator can screen prepared Synthea patients against an AACT trial, inspect
source-linked results, export them, and recover persisted progress after failure.
An authorized local reviewer can record a correction and obtain a new report
version without losing the previous assessment. A developer can run the offline
synthetic regressions and isolated PostgreSQL integration checks without paid
model calls.

## Current boundaries

The application is retrospective and local. It does not diagnose patients,
recommend treatment, enroll participants, contact trial sites, or infer missing
clinical facts. It has no chatbot, autonomous investigation agent or external
assistant protocol. Production authentication and deployment require additional
implementation before any hosted clinical workflow.
