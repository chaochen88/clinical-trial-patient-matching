# Accuracy of the coordinator assessment engine

The evaluator now calls the same `assessment.assess()` and
`assessment.anthropic_interpreter()` used by the coordinator. The Class 9 A/B/C
demo matcher is not used in this configuration.

## Scope

The evaluation uses the frozen Class 9 test split: 192 criteria from 11 patients,
with separate expert answers. Each complete public TrialGPT note is transported
to a profile as verbatim sentence excerpts with stable fact IDs and provenance.
This transport does not extract or infer medical facts. Original sentence IDs
are recovered from the production engine's validated fact citations.

The engine receives the exact released criterion as an unmapped predicate, as
for unmapped PostgreSQL trial criteria. No new reviewed numeric rules are invented.
It uses its production prompt, structured `Interpretation`, quote validation,
2,048-token response limit, 120-second timeout, zero transport retries, and one
repair (at most two model attempts per criterion). Runs use concurrency three.
The source and adapter hashes are frozen in the run manifest.

This measures **pre-review narrative criterion decisions**. It does not measure
Synthea extraction, patient retrieval, reviewed numeric mappings, or final
enrollment decisions. The coordinator's green `assumed_pass` display for missing
exclusions is not counted as a supported clinical clearance. Production narrative
answers retain their `verified=False` status until review; prediction accuracy
and verified decision coverage are separate metrics.

Because the adapter transports literal sentences, it exercises source-quote
validation but does not evaluate extracted assertion, experiencer, or timing
metadata. Those require an extraction benchmark or reviewed production profiles.

Source annotation 883 has a null criterion. Our engine must record it as a
processing failure without a model call. The full 192-case denominator is
retained. Reports additionally show a clearly identified usable-source subset,
so the historical released prediction on that defective row is not mistaken
for something a fresh model could reproduce from the available criterion.

## Comparison already completed locally

The original released TrialGPT GPT-4 predictions were scored against the same
expert labels on the same 192 inputs, after verifying source hashes and every
input field. No external requests were made for this comparison.

| Metric | Released TrialGPT, our 192-case split |
|---|---:|
| Correct criterion decisions | 172 / 192 |
| Accuracy | 89.58% |
| Macro-F1, fixed four labels | 0.8612 |
| Accuracy 95% patient-bootstrap interval | 82.66%–95.29% |
| Evidence F1, nonempty expert references | 0.9083 |
| Erroneous exclusion clearances from expert unknown | 5 |

These are released predictions, not a new reproduction. Historical latency,
model-call counts, and token usage are unavailable. This subset result differs
from the paper's aggregate result because the evaluated cases differ. It is
also only 11 independent patients; trial overlap and possible pretraining
exposure remain limitations.

Artifacts are in `data/class9/trialgpt-released-test-v1/`. Reproduce locally with:

```bash
pixi run python scripts/evaluate_trialgpt_release.py \
  --output data/class9/my-released-comparison
```

## Live evaluation

The user explicitly approved exporting this public dataset to the configured
Anthropic API and Langfuse project. A one-patient validation pilot completed:
7/26 correct (26.92%), 23/26 processing completion, 36 model attempts. The released
TrialGPT comparison was 21/26 correct (80.77%). This one-patient result is not the
final test estimate. The prompt/rules were not tuned after the pilot.

Inspect the [validation experiment in Langfuse](https://us.cloud.langfuse.com/project/cmwocenm305uiad0e8kuun7n4/experiments/results?baseline=f75546e2ff822197).
The frozen 192-case test completed with `claude-haiku-4-5-20251001`.
Inspect the [full test experiment in Langfuse](https://us.cloud.langfuse.com/project/cmwocenm305uiad0e8kuun7n4/experiments/results?baseline=9646c03976126d84).
Reproduce with fresh output folders:

```bash
pixi run class9-evaluate --engine coordinator --split validation --max-patients 1 \
  --output data/class9/coordinator-validation-v1 --live
pixi run class9-evaluate --engine coordinator --split test \
  --output data/class9/coordinator-test-v1 --live
```

The test performs at most 384 model attempts (fewer for the null source row);
validation is additional. The selected model comes from `ANTHROPIC_MODEL` in
the local `.env`. The live runner publishes a versioned Langfuse dataset,
per-case correctness and evidence scores, trace previews, and experiment links.
Expert answers are used only by post-inference evaluators. Historical TrialGPT
outputs are loaded only after our engine's predictions have been saved.

The final comparison includes paired patient-bootstrap intervals, completion
and repair counts, erroneous passes, citations, active latency, returned tokens,
and calls with unavailable usage. Dollar cost is not inferred without pricing.
No test-driven prompt changes are allowed within the frozen evaluation.

## Completed test results

All three rows below use the identical 192 criteria and expert labels from
11 held-out patients. The UI row is calculated from the saved predictions with
the actual `coordinator.screening_outcome()` policy; it performs no extra model
calls. Mapping a displayed `assumed_pass` to `not_met` measures label agreement,
not verified absence of the exclusion.

| System / policy | Correct | Accuracy | Macro-F1 | Accuracy 95% patient-bootstrap interval |
|---|---:|---:|---:|---|
| Production coordinator predictions | 89/192 | 46.35% | 0.3771 | 38.28%–55.50% |
| Coordinator with displayed assumed passes | 134/192 | 69.79% | 0.5259 | 64.57%–75.94% |
| Released TrialGPT GPT-4 predictions | 172/192 | 89.58% | 0.8612 | 82.66%–95.29% |

TrialGPT's advantage over the display-policy result is 19.79 percentage points;
the paired 95% patient-bootstrap interval is 9.27–29.24 points. This comparison
mixes different base models, prompts, and input representations, so it does not
isolate a single architectural improvement. The small patient count limits
generalization to other cohorts.

The main raw-decision disagreement was **70 expert `not_met` labels predicted
as `unknown`**. The engine also predicted no `not_applicable` labels out of nine
reference cases. Its unmapped narrative path requires reviewed executable scope
before it accepts `not_applicable`. These observations identify evaluation and
policy gaps; they do not authorize silently relaxing evidence requirements.

The UI applied 92 assumed passes. That raised reference-label agreement but
produced **22 erroneous exclusion clearances from expert `unknown`**. Raw
coordinator predictions had zero erroneous exclusion clearances and three
erroneous inclusion passes from expert unknown. Released TrialGPT had five
erroneous exclusion clearances from expert unknown and zero erroneous inclusion
passes. These are benchmark disagreement counts, not independently observed
clinical outcomes.

Processing completed for 186/192 cases (96.88%). Five were assessment failures;
one was the missing source criterion 883. All six failures remain in every
full-denominator accuracy calculation. On the separately reported 191 usable
source cases, accuracy is 46.60% for raw predictions, 70.16% with the display
policy, and 89.53% for released TrialGPT.

The live test used 220 model attempts, 900,164 returned input tokens, and 71,883
output tokens; all attempts had usage records. Median active assessment latency
was 3.60 seconds and p95 was 8.89 seconds. These times exclude dataset upload
and experiment scoring overhead. Costs remain unspecified without pricing.
The validation pilot used 36 additional model attempts. Every one of the 192
test rows has a trace ID, and source/adapter content digests match the frozen
configuration after completion.

Evidence sentence F1 on nonempty references was 0.7781 for the coordinator and
0.9083 for released TrialGPT. Empty expert references (110 cases) are reported
separately. Sentence agreement is not a clinical entailment assessment.
Production narrative answers retain `verified=False`, so verified decision
coverage is zero until human review.

Artifacts:

- `data/class9/coordinator-test-v1/manifest.json`: frozen source/model/prompt
  configuration, dataset name, and live experiment URL.
- `data/class9/coordinator-test-v1/accuracy-report/comparison.md`: all three
  configurations, metrics, and error triage.
- `data/class9/coordinator-test-v1/accuracy-report/uncertainty.json`: 1,000
  paired patient-bootstrap replicates, intervals, and system differences.
- `data/class9/coordinator-test-v1/accuracy-report/case-comparison.csv`: every
  expert label, raw prediction, displayed outcome, TrialGPT prediction, and trace ID.
- `data/class9/coordinator-test-v1/accuracy-report/display-policy-audit.json`:
  exact assumed-pass IDs and display policy source digest.

Rebuild the comparison without any model calls:

```bash
pixi run python scripts/summarize_coordinator_accuracy.py \
  data/class9/coordinator-test-v1
```

Verification: 52 relevant tests passed across Class 9, the production-evaluation
adapter, and the existing assessment engine; Ruff and whitespace checks passed.
Any future changes informed by these test errors need a fresh final evaluation.
