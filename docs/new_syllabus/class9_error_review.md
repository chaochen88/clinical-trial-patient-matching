# Class 9 offline source review

This is an engineering review of eight representative rules-only failures or
evidence disagreements from `data/class9/offline-test-v2/A.jsonl`. The original
numbered notes and expert references were inspected locally. It is not an
independent clinical adjudication, and no reference labels were changed.
The matcher and prompts were not tuned from these test cases.

Sources are the pinned release in `class9_evaluation.md`; look up annotation IDs
in `data/class9/dataset/inputs.jsonl` and `references.jsonl`. Here `not_met` for
an exclusion means the exclusion condition is absent.

| Annotation | Expert / A | Stage and source finding | Targeted follow-up |
|---|---|---|---|
| 92 | unknown / unknown | Evidence omission. Sentences 0, 1, 2, 4, 5 provide pulmonary context, but the note does not establish a CT angiogram referral. A cites nothing. | Preserve uncertainty while citing relevant context; do not infer referral from symptoms or laboratory findings. Validate on fresh development examples. |
| 93 | not_met / unknown | Reference-policy disagreement. The short note has no class 3/4 heart-failure assessment and the expert evidence set is empty. | Retain this scored disagreement; request adjudication of absent documentation versus explicit absence before creating any clearance rule. |
| 95 | not_met / unknown | Reference-policy disagreement. No contrast-allergy history appears in the full note; the reference has no supporting sentence IDs. | Audit annotation conventions. Do not change the missing-evidence safety policy merely to fit an empty-reference test label. |
| 96 | not_met / unknown | Negation and polarity. Sentence 6 establishes ability to consent, which contradicts the exclusion predicate of inability. A has no narrative rule. | Add separate development examples for ability versus inability, with predicate polarity and evidence assertions. |
| 98 | unknown / unknown | Evidence omission and compound logic. Sentence 0 supplies age and dyspnea, but not the required triage category. | Cite partial evidence while retaining unknown for the unsatisfied information requirement; verify AND logic on development data. |
| 125 | met / unknown | Narrative assessment coverage. Sentence 0 contains the bipolar history used by the expert; A supports only a narrow age template. The detailed DSM formulation is not independently documented. | Compare B/C and request adjudication where criterion specificity exceeds the note; avoid expanding diagnostic inference from this test alone. |
| 126 | met / unknown | Age expression coverage. Sentence 0 supplies age 26, but the criterion uses a range wording outside A's supported template. | Keep the frozen result. For a later version, broaden range parsing using new development examples and reserve a fresh final test. |
| 883 | not_met / processing failure | Source-input failure. The original criterion text is null. The row remains in the denominator and makes zero model calls. | Obtain a corrected, versioned source row or explicitly retain the data defect. Never invent a criterion or silently discard the case. |

These cases distinguish agreement on a decision from agreement on evidence.
They also expose a tension between conservative missing-evidence behavior and
some released negative exclusion labels. A low benchmark score does not, by
itself, justify treating absent documentation as a safe clearance.

The automated triage file remains labeled pending review because it is a
separate, broader artifact. This table records the eight cases actually examined.
After approved live evaluation, review a spread of B/C failures too; source
inspection of A alone cannot establish LLM or tool failure modes.
