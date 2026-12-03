"""Known metric values, split leakage, failures, and bounded annotation tools."""

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from clinical_trial_patient_matching.criterion_evaluation import (
    INPUT_FIELDS,
    bootstrap,
    evidence_metrics,
    map_label,
    prepare_rows,
    score_rows,
    sentences,
)
from clinical_trial_patient_matching.criterion_matcher import Prediction, run_case


def case(identifier=0, patient="p1", criterion="Age 25 to 65 years", kind="inclusion"):
    return {
        "annotation_id": identifier,
        "patient_id": patient,
        "note": "0. A 58-year-old woman.\n1. No known diabetes.",
        "trial_id": "NCT00000001",
        "criterion_type": kind,
        "criterion_text": criterion,
    }


@pytest.mark.parametrize(
    ("kind", "released", "expected"),
    [
        ("inclusion", "included", "met"),
        ("inclusion", "not included", "not_met"),
        ("exclusion", "excluded", "met"),
        ("exclusion", "not excluded", "not_met"),
        ("inclusion", "not enough information", "unknown"),
        ("exclusion", "not applicable", "not_applicable"),
    ],
)
def test_label_polarity(kind, released, expected):
    assert map_label(kind, released) == expected


def test_invalid_mapping_and_evidence():
    with pytest.raises(ValueError):
        map_label("inclusion", "excluded")
    with pytest.raises(ValueError):
        sentences("An unnumbered note")
    result = evidence_metrics([0, 3, 3], [0])
    assert result["precision"] == 0.5 and result["recall"] == 1
    assert result["f1"] == pytest.approx(2 / 3)
    assert evidence_metrics([1], [])["f1"] is None


def test_patient_grouping_training_audit_and_no_gold_leak():
    rows = []
    for number in range(8):
        for duplicate in range(2):
            item = case(
                number * 2 + duplicate, "sigir-20141" if number == 0 else f"p{number}"
            )
            item["note"] = f"0. A {30 + number}-year-old woman."
            rows.append(
                {
                    **item,
                    "training": bool(duplicate),
                    "expert_eligibility": "included",
                    "expert_sentences": "[0]",
                    "gpt4_answer": "must not leak",
                }
            )
    inputs, _, splits, audit = prepare_rows(rows)
    assert all(set(i) == set(INPUT_FIELDS) for i in inputs)
    assert "sigir-20141" in splits["development"]
    assert not (set(splits["test"]) & set(splits["development"]))
    assert len(audit["training_flag_overlapping_patients"]) == 8
    assert prepare_rows(rows)[2] == splits
    bad = {**case(), "training": True}
    with pytest.raises(ValueError):
        run_case(bad, "A")


def metric_row(
    gold="unknown", prediction="met", kind="inclusion", patient="p1", complete=True
):
    return {
        "input": case(patient=patient, kind=kind),
        "expected": {"status": gold, "sentences": [0]},
        "prediction": {
            "status": prediction,
            "sentences": [0],
            "processing_status": "complete" if complete else "failed",
            "citations_exist": True,
            "latency_seconds": 1.0,
        },
    }


def test_failure_denominator_fixed_labels_and_unsafe_clearances():
    rows = [
        metric_row(),
        metric_row(prediction="not_met", kind="exclusion", patient="p2"),
        metric_row(prediction="unknown", patient="p3", complete=False),
    ]
    metrics = score_rows(rows)
    assert metrics["accuracy"] == 0
    assert metrics["completion_coverage"] == pytest.approx(2 / 3)
    assert metrics["erroneous_inclusion_passes"] == 1
    assert metrics["erroneous_exclusion_clearances"] == 1
    assert metrics["erroneous_passes_from_unknown"] == 2
    assert metrics["confusion_matrix"]["unknown"]["processing_failure"] == 1
    perfect = score_rows([metric_row("met", "met"), metric_row("unknown", "unknown")])
    assert perfect["accuracy"] == 1 and perfect["macro_f1"] == 0.5


def test_paired_patient_bootstrap():
    rows = [
        metric_row("met", "met", patient="p1"),
        metric_row("unknown", "unknown", patient="p2"),
    ]
    rows[1]["input"]["annotation_id"] = 1
    result = bootstrap({"A": rows, "B": rows}, replicates=20)
    assert result["paired_differences"]["B minus A"]["accuracy"] == [0, 0]
    with pytest.raises(ValueError):
        bootstrap({"A": rows, "B": rows[:1]}, replicates=1)


def test_rules_baseline_uses_original_numbering():
    pred = run_case(case(), "A")
    assert pred["status"] == "met" and pred["sentences"] == [0]
    assert pred["model_attempts"] == pred["tool_attempts"] == 0


class FakeModel:
    def bind_tools(self, tools, tool_choice):
        response = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_patient_sentences",
                    "args": {"sentence_ids": [0]},
                    "id": "call-1",
                }
            ],
            usage_metadata={"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
        )
        return SimpleNamespace(invoke=lambda messages: response)

    def with_structured_output(self, schema, include_raw):
        raw = AIMessage(
            content="",
            usage_metadata={"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
        )
        parsed = Prediction(
            patient_id="p1",
            annotation_id=0,
            status="met",
            sentences=[99],
            reason="Invalid citation fixture",
        )
        return SimpleNamespace(invoke=lambda messages: {"parsed": parsed, "raw": raw})


def test_bounded_tool_and_verification_ablation():
    pred = run_case(case(criterion="Has a documented diagnosis"), "C", FakeModel())
    assert pred["status"] == "unknown"
    assert pred["before_verification"]["status"] == "met"
    assert pred["tool_attempts"] == 1 and pred["model_attempts"] == 2
    assert pred["input_tokens"] == 4 and pred["output_tokens"] == 6


def test_model_failure_stays_explicit():
    class BrokenModel:
        def with_structured_output(self, schema, include_raw):
            def fail(messages):
                raise TimeoutError("synthetic deadline")

            return SimpleNamespace(invoke=fail)

    pred = run_case(case(criterion="Has a documented diagnosis"), "B", BrokenModel())
    assert (
        pred["processing_status"] == "failed" and pred["error_type"] == "TimeoutError"
    )
    assert pred["model_attempts"] == 1


def test_missing_source_criterion_remains_a_failure_without_model_calls():
    pred = run_case(case(criterion=None), "B", FakeModel())
    assert pred["processing_status"] == "failed"
    assert pred["error_type"] == "InvalidCase" and pred["model_attempts"] == 0


def test_model_identity_cannot_cross_patients():
    pred = run_case(
        case(patient="different-patient", criterion="Has a documented diagnosis"),
        "B",
        FakeModel(),
    )
    assert pred["processing_status"] == "failed"
    assert pred["error_type"] == "IdentityMismatch"
    assert pred["model_attempts"] == 1
