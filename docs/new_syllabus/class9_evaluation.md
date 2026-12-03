# Class 9: reproducible criterion and retrieval evaluation

The implementation is ready for offline use. Live Anthropic/Langfuse evaluation
requires approval to export this public dataset. Real retrieval relevance labels
and independent PR review remain human review steps. Do not describe those
steps as complete based on passing automated tests.

To evaluate the actual coordinator assessor instead of A/B/C, see
[`coordinator_accuracy.md`](coordinator_accuracy.md). It also records the
locally scored TrialGPT predictions on our exact 192-case test split.

## Run locally

From the project directory in WSL with Pixi available:

```bash
pixi run class9-prepare
pixi run class9-evaluate --split test --output data/class9/my-offline-test
pixi run class9-retrieval
pixi run check
pixi run pytest tests/ -q
```

Preparation reuses the pinned Class 6 download, or downloads the same pinned
Parquet and verifies its SHA-256. Generated data stays under ignored `data/class9/`;
credentials stay in `.env`. Choose a fresh output directory for each experiment.
`--resume` accepts only the identical frozen configuration and inputs.

After approval for this dataset and destination, use a validation pilot before
the held-out run. These commands make paid model calls and upload public notes,
criteria, predictions, and separately stored expert references to Langfuse:

```bash
pixi run class9-evaluate --split validation --max-patients 1 \
  --output data/class9/validation-pilot-v1 --live
pixi run class9-evaluate --split test --output data/class9/test-v1 --live
```

Configure `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`, `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY`, and `LANGFUSE_BASE_URL` locally. No secrets belong in
reports. The runner prints experiment links and saves them in `manifest.json`.
Open those links in Langfuse to compare dataset runs, per-case scores, and traces.
Patient notes and model outputs have visible previews; those previews are capped
at 16,000 serialized characters.

## Frozen data and splits

Source: `ncbi/TrialGPT-Criterion-Annotations`, revision
`1cfcafde94a1560a33b4addc1638664fe28fc059`, 1,015 rows and 53 patients.
The Parquet SHA-256 is
`14c547184fac9b013cd17441fd028845b40150c76b022e58334f5494077e5234`.

| Split | Patients | Criteria | met | not_met | unknown | not_applicable |
|---|---:|---:|---:|---:|---:|---:|
| Development | 31 | 629 | 97 | 323 | 176 | 33 |
| Validation | 11 | 194 | 27 | 95 | 59 | 13 |
| Test | 11 | 192 | 36 | 89 | 58 | 9 |

Seed 42 determines patient groups; identical normalized notes stay together.
The checked-in audit snapshot and exact patient lists are in
[`class9_manifest.json`](class9_manifest.json). Regenerated local manifests also
include source metadata and input/reference hashes.
Teaching patients present in the release go to development. The original
`training` flag overlaps for 44 patients and is audited rather than used as the
split. Trial overlap is listed in the dataset manifest: the test assesses new
patients, not necessarily new protocols. Duplicate notes are checked; broader
semantic variants and possible model pretraining exposure cannot be ruled out.

Only annotation ID, patient ID, complete numbered note, trial ID, criterion type,
and criterion text enter the matcher. References and all released GPT-4 fields
are excluded. Source annotation 883 lacks criterion text; it remains in the
denominator as an `InvalidCase` processing failure without a model call.

Inclusion `included` maps to `met`; exclusion `excluded` also maps to `met`,
meaning the exclusion is present. Missing evidence stays `unknown`, including
exclusions. This evaluation does not use the coordinator UI's assumed-pass
display policy.

## Systems and budgets

| System | Implementation | Maximum model calls / tool calls per criterion |
|---|---|---:|
| A | Narrow explicit age-range rule; other predicates return unknown | 0 / 0 |
| B | A, then structured assessment for unresolved predicates | 1 / 0 |
| C | A, then sentence selection, frozen-note lookup, assessment, citation check | 2 / 1 |
| C without verification | Reuse C's exact output before the citation check | 0 additional |

The C tool is a local LangGraph tool-call implementation, not an MCP server.
It returns at most 12 requested original sentences from the same note available
to B. There is no extra clinical database search in this comparison. Citation
verification checks original IDs and requires citations for decisive answers;
it does not prove clinical entailment. Identity mismatches fail explicitly.

The model, temperature 0, prompt hashes, input hashes, 700 output-token limit,
45-second provider timeout, zero provider retries, and concurrency 3 are frozen
before inference. A deterministic decision skips model calls. Maximum physical
test budget is 576 model calls and 192 lookups, with fewer calls expected from
rules and the missing source criterion. A one-patient validation pilot is extra.
C uses more compute than B, so their difference cannot isolate tool benefit.

Each prediction retains active latency, attempted calls, returned token usage,
missing-usage call counts, input version, scores, and trace ID. Failed calls can
have unavailable token usage. Dollar cost is unknown without configured pricing;
zero dollars must not be inferred from absent pricing. Ablation latency/tokens
are inherited from C and must not be added again to physical totals.

## Reports and interpretation

Each criterion output directory contains:

- `manifest.json`: frozen configuration, selection, labels, and experiment URLs.
- `A.jsonl`, and live `B.jsonl`, `C.jsonl`, `C_without_verification.jsonl`:
  every selected case, prediction, reference, timing, usage, and scores.
- `metrics.json`: accuracy, four-label macro-F1 with zero division 0, class
  supports, confusion matrix including failures, criterion-type breakdowns,
  evidence metrics, processing/identity/citation failures, and erroneous passes.
- `uncertainty.json`: 1,000 patient-cluster bootstrap replicates, 95% percentile
  intervals, and paired differences using identical sampled patients.
- `comparison.md` and `error-analysis.json`: summary and up to 20 errors for
  source review. Automated triage is explicitly marked pending review.

Eight representative offline cases have an engineering source review in
[`class9_error_review.md`](class9_error_review.md); live-system errors still need
their own review.

The local rules-only test (`offline-test-v2`) achieves accuracy **30.73%** and
macro-F1 **0.1304**, with 191/192 completed cases. This is a narrow rule baseline,
not evidence of LLM performance. Its accuracy interval is approximately
23.0%–38.1%; only 11 independent test patients and nine not-applicable rows limit
precision. Score differences require the paired intervals, not point estimates
alone. Empty evidence references are reported separately. Sentence agreement
does not establish that an explanation supports a clinical decision.

## Retrieval and remaining review

`data/class9/retrieval/retrieval.md` re-scores BM25, vector, fusion, and reranked
frozen results for three trials and 20 patients per pool. Ranking and judgment
hashes are saved. Synthetic judgments are authored fixtures, not independent
clinical review. All 60 real pairs currently remain unresolved: real judgment
coverage is 0%, and Recall@10/nDCG@10 are undefined rather than zero.

Complete `data/class9/retrieval/pair-review.jsonl` against each frozen trial query
and source patient profile. Relevance means worth detailed screening, not final
enrollment eligibility. Record a reviewer and source-based rationale; preserve
unresolved cases. Apply reviewed judgments to the original judgment artifact
and rerun the report. Do not reverse TREC/SIGIR patient-to-trial qrels to create
cohort ground truth. Existing stage timings come from the frozen rankings;
the report does not pretend to perform a new reranking run.

Before accepting Class 9 as complete:

- Run the approved validation pilot and frozen A/B/C/ablation test in Langfuse.
- Review up to 20 saved errors against the source, record causes and targeted
  fixes, and distinguish automated analysis from independent clinical review.
- Finish real pair judgments or explicitly retain the retrieval validity limit.
- Obtain independent PR review after Ruff and pytest pass. Never tune on the
  test errors and then report that same test as untouched.

Implementation verification: `pixi run check` passed; `pixi run pytest tests/ -q`
passed all 135 tests, including 15 Class 9 tests. Two upstream Google libraries
issued Python-version deprecation warnings.
