"""Authored synthetic review reference cases and their provenance."""

import json
from pathlib import Path

from clinical_trial_patient_matching.domain.identity import digest

DATASET_NAME = "review-hba1c-synthetic-v1"
REVIEW_FILE = Path(__file__).with_name("review_reference.json")


def reference_cases():
    """Explicit authored labels; independent human/clinical review is not claimed."""
    specs = [
        ("inside", ["Patient HbA1c result for this encounter: 8.2%."], "met", ["e1"]),
        (
            "below",
            ["Patient HbA1c result for this encounter: 5.5%."],
            "not_met",
            ["e1"],
        ),
        (
            "above",
            ["Patient HbA1c result for this encounter: 11.3%."],
            "not_met",
            ["e1"],
        ),
        (
            "lower-bound",
            ["Patient HbA1c result for this encounter: 5.6%."],
            "met",
            ["e1"],
        ),
        (
            "upper-bound",
            ["Patient HbA1c result for this encounter: 9.5%."],
            "met",
            ["e1"],
        ),
        ("missing", [], "unknown", []),
        (
            "conflict-v1",
            [
                "Original encounter result: HbA1c 11.3%.",
                "Fictional addendum for the same encounter: HbA1c 8.2%; unres"
                "olved conflict.",
            ],
            "unknown",
            ["e1", "e2"],
        ),
        (
            "family",
            ["The patient's mother has HbA1c 8.2%. No patient result is recorded."],
            "unknown",
            [],
        ),
        (
            "target-only",
            ["HbA1c was not measured. 8.2% is a target, not an observed result."],
            "unknown",
            [],
        ),
        (
            "conflict-resolved-v2",
            [
                "Original encounter result: HbA1c 11.3%; confirmed by fiction"
                "al review.",
                "Fictional 8.2% addendum marked entered-in-error by that review.",
            ],
            "not_met",
            ["e1"],
        ),
        (
            "unsupported-unit",
            ["HbA1c 60 mmol/mol. No reviewed unit conversion is available."],
            "unknown",
            [],
        ),
        (
            "future-availability",
            [
                "HbA1c 8.2% measured 2021-01-12; first available 2021-01-15, "
                "after the assessment cutoff."
            ],
            "unknown",
            [],
        ),
    ]
    cases = []
    for name, texts, status, support in specs:
        input_value = {
            "case_id": name,
            "criterion": (
                "Patient HbA1c must be 5.6–9.5%, inclusive, for this encounter."
            ),
            "assessment_cutoff": "2021-01-13T23:59:59+00:00",
            "evidence": [
                {"id": f"e{i + 1}", "text": text} for i, text in enumerate(texts)
            ],
        }
        cases.append(
            {
                "id": digest([DATASET_NAME, input_value]),
                "input": input_value,
                "expected_output": {"status": status, "evidence_ids": support},
                "metadata": {
                    "case_version": 2 if name.endswith("v2") else 1,
                    "reference_status": "authored_requires_independent_review",
                    "synthetic": True,
                },
            }
        )
    return cases


def reference_review(cases):
    if not REVIEW_FILE.exists():
        return {"reference_status": "authored_requires_independent_review"}
    review = json.loads(REVIEW_FILE.read_text())
    reference_hash = digest(
        [
            {"input": case["input"], "expected_output": case["expected_output"]}
            for case in cases
        ]
    )
    if review["reference_hash"] != reference_hash:
        raise ValueError("Reference cases changed; obtain a new review")
    return review
