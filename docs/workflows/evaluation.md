# Application evaluation

Evaluation calls the same patient-screening service used by the coordinator.
There is no separate decision engine or autonomous matcher used as a substitute.

## Regression checks

`pixi run test` exercises synthetic source, time, polarity, retrieval and review
cases without paid model requests. These are engineering checks, not clinical
validation. PostgreSQL checks use the isolated `TEST_DATABASE_URL`.

## Criterion evaluation

Optional public criterion annotations measure narrative interpretation separately
from Synthea retrieval. They are evaluation references, not an application patient
source. Preparation separates input text from reference answers and freezes
patient-separated splits and content hashes.

```bash
pixi run prepare-evaluation
pixi run evaluate --split validation --live --max-patients 3   --output data/evaluations/runs/validation-review
```

`--live` explicitly authorizes model calls and requires configured credentials.
Use development cases for error analysis and reserve the test split for a release
assessment. A candidate prompt is an explicit experimental option, never the
application default.

To score recorded predictions without provider calls:

```bash
pixi run evaluate --split validation   --predictions data/evaluations/runs/validation-review/Coordinator.jsonl   --output data/evaluations/reports/recorded-validation
```

Predictions must match the complete selected input/reference set. Missing and
failed cases remain in the denominator. Resume requires identical configuration
and frozen inputs. New runs do not overwrite previous experiments.

Reports include accuracy, label metrics, evidence agreement, unsafe clearances,
completion coverage, latency, usage, bootstrap uncertainty and source-review
queues. Quote overlap does not establish clinical entailment. Evaluate Synthea
candidate recall and end-to-end coordinator usefulness independently.
