# Screening workflow

1. Import Synthea FHIR into the configured patient collection at an explicit cutoff.
   Store normalized profiles, search documents, source hashes and pinned model
   revisions. Existing collections are never overwritten by the importer.
2. Connect to AACT using `AACT_DATABASE_URL`. The coordinator can search by NCT ID
   or title; the worker freezes the selected criteria before assessment. Reviewed
   trial snapshots are available for rule-based replay.
3. Submit a screening job through the web workspace. The API validates its inputs
   and persists the job before launching a background process.
4. Retrieve and rerank patient candidates. Keep evidence gaps and disclose search
   coverage and candidate limits.
5. Call the shared screening service for every candidate. Evaluate reviewed rules,
   optionally interpret narratives, validate sources and aggregate findings.
6. Persist completed patient reports and display pass/fail/unresolved evidence.
   Export CSV after completion, cancellation or failure.
7. Use the review API or CLI to confirm sourced corrections, rerun assessment and
   save a new report version. Acceptance is separate from evidence correction.

The progress panel displays a description and recent timestamped activity for
each stage. It reports criterion counts, prepared Synthea evidence, embedding and
reranking models, per-patient evidence loading, criterion checks and actual AI
interpretation calls when enabled. FHIR extraction is identified as import-time
preparation; trial source parsing is distinguished from model interpretation.
The latest eight activity updates per stage persist with the screening job.

Missing or unverified evidence remains unresolved. A completed job does not imply
eligibility, and report acceptance does not clear unknown exclusions.

See [Setup](../runbooks/local-development.md),
[Architecture](../architecture/overview.md), and
[Evaluation](evaluation.md).
