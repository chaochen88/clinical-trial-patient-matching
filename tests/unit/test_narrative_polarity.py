"""Narrative predicate truth must not be confused with screening success."""

import pytest
from pydantic import ValidationError

from clinical_trial_patient_matching.assessment.engine import NarrativeInterpretation
from clinical_trial_patient_matching.workers.screening_jobs import screening_outcome
from evaluations.experiments.assessment_adapter import run_coordinator_case


def case(kind="exclusion", predicate="Active infection"):
    return {
        "annotation_id": 1,
        "patient_id": "synthetic-polarity-patient",
        "note": "0. The patient has no active infection.",
        "trial_id": "NCT00000001",
        "criterion_type": kind,
        "criterion_text": predicate,
    }


def response(context, status, truth):
    fact = context["facts"][0]
    return {
        "status": status,
        "predicate_truth": truth,
        "evidence_state": "supported",
        "citations": [{"fact_id": fact["fact_id"], "quote": fact["quote"]}],
        "reason": "Literal predicate assessed against the supplied source.",
    }


def test_exclusion_truth_status_contradiction_gets_repaired_not_silently_flipped():
    feedback_seen = []

    def interpret(context, feedback):
        feedback_seen.append(list(feedback))
        return response(context, "not_met" if feedback else "met", "false")

    result = run_coordinator_case(case(), interpreter=interpret)
    assert result["status"] == "not_met"
    assert result["processing_status"] == "complete"
    assert result["model_attempts"] == 2
    assert "Predicate truth/status contradiction" in feedback_seen[1][0]
    assert result["engine_result"]["attempts"][0]["response"]["status"] == "met"
    assert result["engine_result"]["predicate_truth"] == "false"
    assert not result["verified"]
    assert screening_outcome(result["engine_result"]) == "pass"


def test_repeated_contradiction_fails_closed():
    result = run_coordinator_case(
        case(), interpreter=lambda context, feedback: response(context, "met", "false")
    )
    assert result["status"] == "unknown"
    assert result["processing_status"] == "failed"
    assert result["model_attempts"] == 2
    assert screening_outcome(result["engine_result"]) == "unknown"


def test_negated_inclusion_predicate_is_not_mistaken_for_negative_truth():
    result = run_coordinator_case(
        case("inclusion", "No active infection"),
        interpreter=lambda context, feedback: response(context, "met", "true"),
    )
    assert result["status"] == "met"
    assert result["processing_status"] == "complete"


def test_present_exclusion_is_met_and_fails_screening():
    source = {**case(), "note": "0. Active infection confirmed."}
    result = run_coordinator_case(
        source, interpreter=lambda context, feedback: response(context, "met", "true")
    )
    assert result["status"] == "met"
    assert screening_outcome(result["engine_result"]) == "fail"


def test_new_model_schema_requires_truth_and_preserves_unknown():
    payload = {
        "status": "unknown",
        "evidence_state": "missing",
        "citations": [],
        "reason": "No infection history.",
        "follow_up": "Obtain the infection history.",
    }
    with pytest.raises(ValidationError, match="predicate_truth"):
        NarrativeInterpretation.model_validate(payload)
    parsed = NarrativeInterpretation.model_validate(
        {**payload, "predicate_truth": "unknown"}
    )
    assert parsed.status == "unknown"
