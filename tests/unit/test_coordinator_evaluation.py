"""Evaluation invokes the production assessor and preserves source citations."""

import hashlib
import json

import duckdb
import pytest

from evaluations.error_analysis.compare import compare
from evaluations.experiments.assessment_adapter import (
    adapt_case,
    released_trialgpt,
    run_coordinator_case,
)


@pytest.fixture
def source_case():
    return {
        "annotation_id": 1,
        "patient_id": "synthetic-evaluation-patient",
        "note": "0. No known diabetes.\n1. The patient can provide informed consent.",
        "trial_id": "NCT00000001",
        "criterion_type": "inclusion",
        "criterion_text": "Able to provide informed consent",
    }


def test_revision_comparison_checks_identity_and_counts_unsafe_clearance(source_case):
    old = {
        "input": source_case,
        "expected": {"status": "unknown"},
        "prediction": {"status": "unknown", "processing_status": "complete"},
    }
    old["input"] = {**source_case, "criterion_type": "exclusion"}
    new = {
        **old,
        "prediction": {"status": "not_met", "processing_status": "complete"},
    }
    report = compare([old], [new])
    assert report["before"]["correct"] == 1
    assert report["after"]["correct"] == 0
    assert report["after"]["erroneous_exclusion_clearances"] == 1
    with pytest.raises(ValueError, match="match exactly"):
        compare([old], [{**new, "expected": {"status": "not_met"}}])
    with pytest.raises(ValueError, match="Duplicate"):
        compare([old, old], [new])


def test_verbatim_adapter_preserves_full_note_without_gold(source_case):
    profile, trial, criterion, ids = adapt_case(source_case)
    assert {f.original["text"] for f in profile.facts} == {source_case["note"]}
    assert set(ids.values()) == {0, 1}
    assert criterion.rule is None and not criterion.reviewed_mapping
    assert trial.criteria == [criterion]
    assert profile.configuration["semantic_extraction"] is False
    with pytest.raises(ValueError):
        adapt_case({**source_case, "expert_eligibility": "included"})


def test_real_assessor_maps_validated_fact_citations_to_sentences(source_case):
    def interpret(context, feedback):
        assert not feedback
        fact = context["facts"][1]
        return {
            "status": "met",
            "evidence_state": "supported",
            "citations": [{"fact_id": fact["fact_id"], "quote": fact["quote"]}],
            "reason": "Explicit consent ability in source.",
        }

    pred = run_coordinator_case(source_case, interpreter=interpret)
    assert pred["processing_status"] == "complete" and pred["status"] == "met"
    assert pred["sentences"] == [1] and pred["model_attempts"] == 1
    assert pred["engine_result"]["method"] == "narrative_interpretation"
    assert not pred["verified"]  # Production engine requires human review.


def test_real_assessor_retains_failed_citation_repairs(source_case):
    def invalid(context, feedback):
        return {
            "status": "met",
            "evidence_state": "supported",
            "citations": [{"fact_id": "invented", "quote": "invented"}],
            "reason": "Invalid fixture",
        }

    pred = run_coordinator_case(source_case, interpreter=invalid)
    assert pred["processing_status"] == "failed"
    assert pred["model_attempts"] == 2 and pred["calls_without_usage"] == 2
    assert len(pred["engine_result"]["attempts"]) == 2
    missing = run_coordinator_case({**source_case, "criterion_text": None})
    assert missing["error_type"] == "InvalidCase" and missing["model_attempts"] == 0


def test_released_predictions_require_verified_source_and_identical_inputs(
    source_case, tmp_path
):
    row = {
        **source_case,
        "gpt4_eligibility": "included",
        "gpt4_sentences": "[1]",
        "gpt4_explanation": "Synthetic released prediction",
    }
    raw = tmp_path / "source.json"
    raw.write_text(json.dumps(row))
    parquet = tmp_path / "source.parquet"
    with duckdb.connect() as conn:
        conn.read_json(str(raw)).write_parquet(str(parquet))
    manifest = {
        "source": {
            "files": [parquet.name],
            "sha256": {parquet.name: hashlib.sha256(parquet.read_bytes()).hexdigest()},
        }
    }
    gold = {1: {"status": "met", "sentences": [1]}}
    rows = released_trialgpt([source_case], gold, manifest, tmp_path)
    assert rows[0]["prediction"]["status"] == "met"
    assert rows[0]["prediction"]["sentences"] == [1]
    assert rows[0]["prediction"]["latency_unavailable"]
    with pytest.raises(ValueError, match="identity/content"):
        released_trialgpt(
            [{**source_case, "note": "changed"}], gold, manifest, tmp_path
        )
    parquet.write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        released_trialgpt([source_case], gold, manifest, tmp_path)
